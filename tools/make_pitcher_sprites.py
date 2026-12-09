"""Turn a video of a pitcher's delivery into a game sprite set.

    uv run --with ultralytics python -m tools.make_pitcher_sprites CLIP \\
        --start 3.6 --end 6.0 --throws R --out sprite_builds/wheeler

    # Lifelike: every video frame, at the real delivery's speed
    ... --frames all --timing video

CLIP is any video ffmpeg/OpenCV can read: a downloaded clip or a screen
recording (black borders around the player are cropped automatically).
--start/--end bracket one delivery: start in the set position, end on the
finish of the follow-through (the pose you want held after the pitch, not
the walk off the mound). Everything else has a default.

What a run does:

1. Finds the pitcher in every frame with a YOLO pose model and tracks him, so
   the umpire, fielders and crowd are ignored.
2. Follows the background from frame to frame to undo camera pans and zooms.
   Every frame is mapped into the first frame's coordinates, so what is left
   is the pitcher's own movement (the stride, the drop), which becomes the
   per-frame x/y offsets the game draws each sprite at.
3. Picks the frames to use. --frames all (with --timing video) takes every
   distinct frame from the start of the motion: the smoothest, most lifelike
   animation, a sprite every ~33 ms for 30 fps video. Otherwise it picks
   --frames keyframes: the set position, then the leg lift, the stride
   and arm action, and the follow-through, each phase ending exactly on the
   top of the leg lift, the release and the last frame (roughly the 1/5/5/3
   split of the hand-made sets). Release is the last frame with the throwing
   arm straight and the hand above the shoulder, or --release.
4. Cuts each keyframe out with SAM 2, prompted with the pitcher's box and
   joints; takes away other players near him (a fielder behind him), anything
   far from his skeleton, and scenery touching his outline that matches the
   empty background; then smooths the outline (see `segment`). --denet paints
   out a backstop net first; --cut-grass cuts out grass seen through a gap
   (between the glove and his chest), and --despill green takes the grass
   tint out of an arm blurred against it.
5. Scales the set so the first frame is --height px tall and writes
   1.png .. N.png, the same layout `AssetManager.load_pitcher_sprites` loads.
   Edge colours come from inside the pitcher, and the outline is crisp, so
   there's no light fringe on the game's black background.
6. Writes draw_pitcher.txt: a timeline and draw_pitcher() to paste into
   pitchers/<Name>.py, plus the release_point: the tip of the throwing hand
   in the release sprite, where the ball appears. The timing copies the
   hand-made sets, not the video: the set position is held, each sprite
   after it is up a little shorter than the last as the arm speeds up, the
   release sprite comes up at --windup-ms for --release-ms as the ball
   appears, the follow-through flashes by and the finish is held (see
   `timeline`). --timing video instead plays the frames at the real
   delivery's own speed with release at --windup-ms (see `video_timeline`);
   use it with --frames all to look like the video. --retime redoes just the
   timing of an existing build.
7. Writes sheet.png (every sprite on black, its time window and offset) and
   preview.gif (the animation at game speed, offsets applied) to check by eye.
   Look at them closely: a fielder standing right behind him, or a glove
   the same colour as the wall behind it, can still go wrong. Fix those by
   rerunning with --remove-point N:X,Y on the stray bit of sprite N, or
   --add-point N:X,Y on the part it missed (X,Y as fractions of the video
   frame, like --at); the sprite numbers don't change between runs.
   --remove-point takes away what is under the point even where it touches
   him (dirt seen through a gap, something falling past his leg).

The camera angle matters more than anything here. The game views the pitcher
from behind home plate, so the clip should be shot from there too (umpire or
"high home" broadcast angle, or a fan video from behind the backstop). A side
view can't be turned into a front view in 2D. The run prints a rough estimate
of the camera angle from how far the stride moves sideways on screen.

Models (downloaded on first use into --weights-dir, ~500 MB):
  yolo11m-pose.pt  person boxes + 17 joints
  sam2.1_l.pt      segmentation
Runs on CPU (a 14-frame set takes about 5-8 minutes); --device cuda or mps
to use a GPU.
"""

import argparse
import json
import math
import os
import sys
import warnings

import cv2
import numpy as np

# COCO keypoint indices, as YOLO pose returns them.
L_SHOULDER, R_SHOULDER = 5, 6
L_ELBOW, R_ELBOW = 7, 8
L_WRIST, R_WRIST = 9, 10
L_HIP, R_HIP = 11, 12
L_ANKLE, R_ANKLE = 15, 16

# Where the existing pitchers stand on screen, so a new set lines up with
# them without hand-tuning: the first frame's horizontal centre sits this
# many px left of screen centre, and its feet this many px below a third of
# the screen height (Yamamoto, Sasaki and deGrom all land within a few px).
X_CENTRE_FROM_MID = -12
FEET_BELOW_THIRD = 290

# MLB stride length (ankle to ankle at foot strike) as a fraction of the
# pitcher's height. Used only to estimate the camera angle.
STRIDE_FRACTION = 0.8


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="Cut a pitcher's delivery out of a video into game sprites.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument("video", nargs="?", help="the clip (not needed with --retime)")
    p.add_argument("--out", required=True, help="output directory")
    p.add_argument("--start", type=float, default=0.0, help="clip start, seconds")
    p.add_argument("--end", type=float, default=None, help="clip end, seconds (default: end of video)")
    p.add_argument("--throws", choices=["R", "L"], help="required unless --retime")
    p.add_argument("--frames", default="14",
                   help="number of sprites, or 'all' for every distinct video frame from the start of the "
                        "motion to --end (smoothest; pair it with --timing video)")
    p.add_argument("--timing", choices=["hand", "video"], default="hand",
                   help="'hand': paced like the hand-made sets (held set position, sprites shortening "
                        "toward release, quick follow-through). 'video': the real delivery's own timing, "
                        "with the release sprite at --windup-ms")
    p.add_argument("--slowmo", type=float, default=1.0,
                   help="with --timing video: how many times slower than real life the clip plays "
                        "(2 for a half-speed replay)")
    p.add_argument("--height", type=int, default=118, help="height of sprite 1 in game px")
    p.add_argument("--release", type=float, default=None,
                   help="time of ball release, seconds (default: detected)")
    p.add_argument("--windup-ms", type=int, default=1100,
                   help="game ms from start of the pitch to release (Pitcher windup_time)")
    p.add_argument("--hold-ms", type=int, default=250,
                   help="how long sprite 1 (the set position) is held before the motion starts")
    p.add_argument("--release-ms", type=int, default=20,
                   help="how long the release sprite is up once the ball has appeared")
    p.add_argument("--follow-ms", type=int, default=25,
                   help="how long each follow-through sprite is up before the last one, which is held")
    p.add_argument("--retime", action="store_true",
                   help="only redo the timing of the build already in --out (from its sprites.json): "
                        "rewrites draw_pitcher.txt, sheet.png and preview.gif, no video needed")
    p.add_argument("--spacing", choices=["mixed", "motion", "time"], default="mixed",
                   help="within each phase (leg lift, arm action, follow-through), spread keyframes "
                        "evenly by body movement, evenly in time, or half and half")
    p.add_argument("--straighten", choices=["auto", "on", "off"], default="auto",
                   help="keep the hips from sliding sideways (the stride seen from an off-centre "
                        "camera); auto turns it on when the camera is more than 15 deg off")
    p.add_argument("--at", type=float, nargs=2, metavar=("X", "Y"), default=None,
                   help="track the person at this point of the first frame, as fractions of the video's "
                        "width and height (0.5 0.4 = middle, a bit above centre) instead of the tallest "
                        "one; needed when the catcher or a hitter is bigger than the pitcher")
    p.add_argument("--denet", type=int, nargs="?", const=4, default=0, metavar="PX",
                   help="paint out a backstop net (dark lines up to PX source pixels wide, default 4) "
                        "before cutting the pitcher out; for footage shot from behind the plate")
    p.add_argument("--crop", type=int, nargs=4, metavar=("X", "Y", "W", "H"), default=None,
                   help="crop the video to this rectangle (source px) instead of auto-detecting borders")
    p.add_argument("--analysis-width", type=int, default=960,
                   help="frames are downscaled to this width for tracking")
    p.add_argument("--pose-model", default="yolo11m-pose.pt")
    p.add_argument("--sam-model", default="sam2.1_l.pt",
                   help="segmentation weights; sam2.1_b.pt is ~2x faster with rougher outlines")
    p.add_argument("--add-point", action="append", default=[], metavar="N:X,Y",
                   help="tell the cut-out that this spot belongs to the pitcher in sprite N (X,Y as "
                        "fractions of the video frame, like --at): for a glove, hand or leg it missed, "
                        "even outside his box (a kicked-back leg). --remove-points near it keep the "
                        "scenery behind it out. Repeatable. Sprite numbers stay the same between runs "
                        "with the same options")
    p.add_argument("--remove-point", action="append", default=[], metavar="N:X,Y",
                   help="the same for a spot that is NOT the pitcher (a blob it kept)")
    p.add_argument("--cut-strip", action="append", default=[], metavar="X0,Y0,X1,Y1",
                   help="a thin white strip of scenery right behind him (a base, a chalk line) that "
                        "sticks out of his legs in the cut-out: the rectangle around it, as fractions of "
                        "the whole video frame. Thin white parts inside it are cut away; his legs, "
                        "arms and glove are not. Repeatable")
    p.add_argument("--keep-ball", dest="erase_ball", action="store_false",
                   help="don't erase the pitched ball from the sprites after release (the game draws "
                        "its own ball)")
    p.add_argument("--cut-grass", action="store_true",
                   help="cut out grass showing through gaps in the cut-out (between the glove and his "
                        "chest, his arm and his side). Leave it off for green uniforms")
    p.add_argument("--despill", choices=["none", "green"], default="none",
                   help="'green': take the green cast out of parts blurred against grass (an arm "
                        "swinging fast). Leave it off for green uniforms")
    p.add_argument("--no-bg-trim", dest="bg_trim", action="store_false",
                   help="don't trim pixels along his outline that match the empty background")
    p.add_argument("--device", default=None,
                   help="torch device for the models: cpu, cuda, mps (default: CUDA if present, else CPU)")
    p.add_argument("--weights-dir", default=os.path.join(os.path.expanduser("~"), ".cache", "strikefactor-sprites"))
    p.add_argument("--debug", action="store_true", help="also write debug.png: keyframes with box, joints and mask")
    return p.parse_args(argv)


# --------------------------------------------------------------------- video

def read_clip(path, start, end, analysis_width):
    """Every frame between start and end: timestamps, source indices and a
    downscaled copy for tracking. Full-resolution frames are re-read later,
    only for the keyframes."""
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        sys.exit(f"can't open {path}")
    times, indices, small, diffs = [], [], [], []
    idx = -1
    full_shape = None
    last = None
    while True:
        ok = cap.grab()
        if not ok:
            break
        idx += 1
        t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
        if t < start:
            continue
        if end is not None and t > end:
            break
        ok, frame = cap.retrieve()
        if not ok:
            break
        full_shape = frame.shape
        k = analysis_width / frame.shape[1]
        f = cv2.resize(frame, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
        diffs.append(np.inf if last is None else float(cv2.absdiff(f, last).mean()))
        last = f
        small.append(f)
        times.append(t)
        indices.append(idx)
    cap.release()
    # A screen recording (or a 60 fps upload of 30 fps video) repeats frames,
    # re-encoded so they aren't quite identical. A repeat changes far less
    # than the real frames around it; repeats add nothing and would read as
    # the body stopping dead every other frame.
    d = np.array(diffs)
    keep = []
    for i in range(len(d)):
        window = d[max(1, i - 3):i + 4]
        window = window[np.isfinite(window)]
        floor = max(0.6, 0.4 * np.percentile(window, 75)) if len(window) else 0
        if not np.isfinite(d[i]) or d[i] >= floor:
            keep.append(i)
    times = [times[i] for i in keep]
    indices = [indices[i] for i in keep]
    small = [small[i] for i in keep]
    if len(small) < 4:
        sys.exit(f"only {len(small)} distinct frames between {start}s and {end}s")
    return np.array(times), indices, small, full_shape


def read_full_frames(path, wanted):
    """Full-resolution frames at the given source indices."""
    wanted = set(wanted)
    out = {}
    cap = cv2.VideoCapture(path)
    idx = -1
    while wanted - out.keys():
        if not cap.grab():
            break
        idx += 1
        if idx in wanted:
            out[idx] = cap.retrieve()[1]
    cap.release()
    return out


def longest_run(flags):
    best, cur, best_start, cur_start = 0, 0, 0, 0
    for i, f in enumerate(flags):
        if f:
            if cur == 0:
                cur_start = i
            cur += 1
            if cur > best:
                best, best_start = cur, cur_start
        else:
            cur = 0
    return best_start, best_start + best


def detect_content_rect(small):
    """The video inside a screen recording: the largest block of rows and
    columns that aren't the player's near-black surround."""
    stack = np.stack(small[:: max(1, len(small) // 30)]).astype(np.float32)
    bright = stack.max(axis=3).mean(axis=0)
    cols, rows = bright.mean(axis=0), bright.mean(axis=1)
    x0, x1 = longest_run(cols > max(24, 0.45 * np.percentile(cols, 75)))
    y0, y1 = longest_run(rows > max(24, 0.45 * np.percentile(rows, 75)))
    return x0, y0, x1 - x0, y1 - y0


# ------------------------------------------------------------- pitcher track

def iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def detect_people(model, frames, device=None):
    dets = []
    for i, f in enumerate(frames):
        imgsz = int(math.ceil(max(f.shape[:2]) / 32) * 32)
        r = model(f, imgsz=imgsz, device=device, verbose=False)[0]
        boxes = r.boxes.xyxy.cpu().numpy() if r.boxes is not None else np.zeros((0, 4))
        kps = r.keypoints.data.cpu().numpy() if r.keypoints is not None else np.zeros((0, 17, 3))
        dets.append((boxes, kps))
        if i % 20 == 0:
            print(f"  pose {i + 1}/{len(frames)}", flush=True)
    return dets


def track_pitcher(dets, frame_shape, at=None):
    """One box and set of joints per frame for the pitcher, and which
    detection he was (-1 if none). Frames where he can't be found carry the
    last box forward with zero joint confidence. `at` is a point in frame
    pixels; without it the tallest person in the first frame is taken."""
    h, w = frame_shape[:2]
    boxes, kps, found, picks = [], [], [], []
    prev = None
    for b, k in dets:
        pick = None
        if len(b):
            if prev is None:
                if at is not None:
                    px, py = at
                    centres = np.stack([(b[:, 0] + b[:, 2]) / 2, (b[:, 1] + b[:, 3]) / 2], 1)
                    inside = (b[:, 0] <= px) & (px <= b[:, 2]) & (b[:, 1] <= py) & (py <= b[:, 3])
                    d = np.hypot(centres[:, 0] - px, centres[:, 1] - py) - inside * 1e6
                    pick = int(np.argmin(d))
                else:
                    pick = int(np.argmax(b[:, 3] - b[:, 1]))
            else:
                scores = [iou(prev, bb) for bb in b]
                j = int(np.argmax(scores))
                if scores[j] > 0.2:
                    pick = j
                else:
                    pc = np.array([(prev[0] + prev[2]) / 2, (prev[1] + prev[3]) / 2])
                    centres = np.stack([(b[:, 0] + b[:, 2]) / 2, (b[:, 1] + b[:, 3]) / 2], 1)
                    d = np.hypot(*(centres - pc).T)
                    j = int(np.argmin(d))
                    if d[j] < 0.5 * (prev[3] - prev[1]):
                        pick = j
        picks.append(-1 if pick is None else pick)
        if pick is None:
            if prev is None:
                boxes.append(None)
                kps.append(None)
            else:
                boxes.append(prev.copy())
                kk = kps[-1].copy()
                kk[:, 2] = 0
                kps.append(kk)
            found.append(False)
        else:
            prev = b[pick].copy()
            boxes.append(prev.copy())
            kps.append(k[pick].copy())
            found.append(True)
    first = next((i for i, f in enumerate(found) if f), None)
    if first is None:
        sys.exit("no person found in the clip")
    for i in range(first):  # back-fill frames before the first detection
        boxes[i] = boxes[first].copy()
        kps[i] = kps[first].copy()
        kps[i][:, 2] = 0
    return np.array(boxes), np.array(kps), np.array(found), picks


# ------------------------------------------------------------- camera motion

def to3(a):
    m = np.eye(3)
    m[:2] = a
    return m


def camera_path(frames, boxes):
    """For each frame, the 3x3 similarity transform taking its pixels to the
    first frame's pixels, estimated from background features with the
    pitcher masked out. Returns (transforms, unreliable frame numbers)."""
    grays = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in frames]
    h, w = grays[0].shape
    border = int(0.05 * min(h, w))
    out = [np.eye(3)]
    weak = []
    for i in range(1, len(grays)):
        mask = np.zeros((h, w), np.uint8)
        mask[border:h - border, border:w - border] = 255
        for b in (boxes[i - 1], boxes[i]):
            bw, bh = b[2] - b[0], b[3] - b[1]
            x0, y0 = int(max(0, b[0] - 0.15 * bw)), int(max(0, b[1] - 0.15 * bh))
            x1, y1 = int(min(w, b[2] + 0.15 * bw)), int(min(h, b[3] + 0.15 * bh))
            mask[y0:y1, x0:x1] = 0
        pts = cv2.goodFeaturesToTrack(grays[i - 1], 1000, 0.01, 7, mask=mask)
        a = None
        if pts is not None and len(pts) >= 12:
            nxt, st, _ = cv2.calcOpticalFlowPyrLK(grays[i - 1], grays[i], pts, None,
                                                  winSize=(21, 21), maxLevel=3)
            ok = st.ravel() == 1
            if ok.sum() >= 12:
                a, inl = cv2.estimateAffinePartial2D(nxt[ok], pts[ok], method=cv2.RANSAC,
                                                     ransacReprojThreshold=1.5)
                if a is None or inl.sum() < max(12, 0.25 * ok.sum()):
                    a = None
        if a is None:
            weak.append(i)
            a = np.eye(3)[:2]
        out.append(out[-1] @ to3(a))  # this frame -> previous -> ... -> first
    return np.array(out), weak


def apply(m, pts):
    pts = np.asarray(pts, np.float64)
    return pts @ m[:2, :2].T + m[:2, 2]


# ------------------------------------------------------------- keyframes

def world_keypoints(kps, cams, smooth=True):
    out = kps.copy()
    for i in range(len(kps)):
        out[i, :, :2] = apply(cams[i], kps[i, :, :2])
    if not smooth:
        return out
    # Median over 3 frames: YOLO joints jitter a few px frame to frame, which
    # would otherwise read as motion during the motionless set position.
    sm = out.copy()
    for i in range(1, len(out) - 1):
        sm[i, :, :2] = np.median(out[i - 1:i + 2, :, :2], axis=0)
    return sm


def body_motion(wk, ref_h):
    """Per-frame body movement (mean joint displacement / height), with the
    jitter floor removed."""
    d = np.zeros(len(wk))
    for i in range(1, len(wk)):
        c = (wk[i, :, 2] > 0.3) & (wk[i - 1, :, 2] > 0.3)
        if c.sum() >= 4:
            d[i] = np.linalg.norm(wk[i, c, :2] - wk[i - 1, c, :2], axis=1).mean() / ref_h
    # What's left of the jitter after smoothing: about 1 px at 450 px tall.
    return np.clip(d - 0.003, 0, None)


def elbow_angle(sh, el, wr):
    a, b = sh[:2] - el[:2], wr[:2] - el[:2]
    c = np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def detect_release(wk, times, throws, ref_h):
    """(release frame, top-of-leg-lift frame).

    Video rarely catches the ball leaving the hand, so release is the last
    frame of the first stretch where the throwing arm is straight (elbow >
    145 deg) with the hand above the shoulder: the elbow snaps straight just
    before the ball goes, and the next frame has the arm sweeping down
    across the body. That holds from any camera angle. Pass unsmoothed
    joints: release is often a single frame.

    The leg lift is the highest either foot gets before release (after it,
    a big follow-through kick can go higher still).

    If the arm's joints aren't seen well enough (or he throws sidearm), fall
    back to the frame before the hand's fastest movement after the leg lift,
    which from behind the plate tends to land a frame or two late (the arm
    moving toward the camera barely moves on screen; the sweep across the
    body afterwards does)."""
    if throws == "R":
        sh_i, el_i, wr_i = R_SHOULDER, R_ELBOW, R_WRIST
    else:
        sh_i, el_i, wr_i = L_SHOULDER, L_ELBOW, L_WRIST

    def highest_foot(upto):
        ank = wk[:upto, [L_ANKLE, R_ANKLE]]
        y = np.where(ank[..., 2] > 0.3, ank[..., 1], np.inf).min(axis=1)
        return int(np.argmin(y)) if np.isfinite(y).any() else 0

    run = []
    for i in range(1, len(wk)):
        sh, el, wr = wk[i, sh_i], wk[i, el_i], wk[i, wr_i]
        ok = min(sh[2], el[2], wr[2]) > 0.3
        if ok and elbow_angle(sh, el, wr) > 145 and sh[1] > wr[1]:
            run.append(i)
        elif run:
            break
    if run:
        release = run[-1]
        return release, highest_foot(release)

    lift = highest_foot(int(0.7 * len(wk)) + 1)
    best, best_v = None, -1.0
    for i in range(max(1, lift + 1), len(wk)):
        a, b = wk[i - 1, wr_i], wk[i, wr_i]
        dt = times[i] - times[i - 1]
        if a[2] < 0.2 or b[2] < 0.2 or dt <= 0:
            continue
        v = np.hypot(*(b[:2] - a[:2])) / ref_h / dt
        if v > best_v:
            best, best_v = i - 1, v
    return (best if best is not None else int(0.7 * len(wk))), lift


# Share of the sprites (after the set position) given to each phase: leg
# lift, stride and arm action up to release, follow-through. Nearly all the
# game time is before release (the follow-through flashes by in a few tens
# of ms, see `timeline`), so that is where the sprites go: the hand-made sets
# have one or two sprites after release.
PHASE_SHARE = (0.30, 0.55, 0.15)


def pick_keyframes(n, motion, times, lift, release, spacing):
    """Keyframe indices: the set position, then the leg lift, the stride and
    arm action, and the follow-through, each phase ending exactly on the top
    of the leg lift, the release and the last frame. Within a phase frames
    are spread by `spacing`: evenly by body movement, evenly in time, or half
    and half."""
    m = len(times)
    cum_motion = np.cumsum(motion)
    onset = min(int(np.searchsorted(cum_motion, 0.01 * cum_motion[-1])), lift)
    dt = np.diff(times, prepend=times[0])
    w_motion = motion / max(motion.sum(), 1e-9)
    w_time = dt / max(dt.sum(), 1e-9)
    w = {"motion": w_motion, "time": w_time, "mixed": 0.5 * w_motion + 0.5 * w_time}[spacing]

    rest = n - 1
    bounds = [(max(onset - 1, 0), lift), (lift, release), (release, m - 1)]
    # A phase can't use more frames than it has (a quick leg lift may span
    # only a few); what it can't use goes to the others.
    avail = [max(0, b - a) for a, b in bounds]
    want = [rest * share for share in PHASE_SHARE]
    counts = [min(round(w), c) for w, c in zip(want, avail)]
    while sum(counts) < rest and any(c < a for c, a in zip(counts, avail)):
        j = max((k for k in range(3) if counts[k] < avail[k]), key=lambda k: want[k] - counts[k])
        counts[j] += 1
    while sum(counts) > rest:
        j = max(range(3), key=lambda k: counts[k] - want[k])
        counts[j] -= 1
    phases = [(a, b, c) for (a, b), c in zip(bounds, counts)]
    idx = [0]
    for a, b, k in phases:
        if k <= 0 or b <= a:
            continue
        cum = np.cumsum(w[a + 1:b + 1])
        for j in range(1, k + 1):
            t = cum[-1] * j / k
            idx.append(a + 1 + min(int(np.searchsorted(cum, t - 1e-12)), len(cum) - 1))
    idx = idx[:n]
    while len(idx) < n:  # a phase too short for its share: fill the biggest gap
        gaps = np.diff(idx)
        g = int(np.argmax(gaps))
        idx.insert(g + 1, idx[g] + gaps[g] // 2)
    # Distinct and increasing, keeping the release frame where it is.
    idx = sorted(idx)
    for k in range(1, len(idx)):
        if idx[k] <= idx[k - 1]:
            idx[k] = idx[k - 1] + 1
    for k in range(len(idx) - 1, -1, -1):
        idx[k] = min(idx[k], m - 1 - (len(idx) - 1 - k))
        if k + 1 < len(idx) and idx[k] >= idx[k + 1]:
            idx[k] = idx[k + 1] - 1
    if idx[0] < 0 or len(set(idx)) < n:
        sys.exit(f"clip has {m} distinct frames, too few for {n} sprites; lower --frames")
    if release not in idx:
        j = int(np.argmin([abs(i - release) for i in idx[1:]])) + 1
        idx[j] = release
    return idx


def estimate_yaw(wk, lift, release, ref_h):
    """Degrees between the camera and the line to home plate, from how far
    apart the ankles look sideways at stride. ~0 from behind home plate,
    ~90 from the side."""
    sep = 0.0
    for i in range(lift, release + 1):
        l, r = wk[i, L_ANKLE], wk[i, R_ANKLE]
        if l[2] > 0.3 and r[2] > 0.3:
            sep = max(sep, abs(l[0] - r[0]) / ref_h)
    return math.degrees(math.asin(min(1.0, sep / STRIDE_FRACTION)))


# ------------------------------------------------------------- cut-outs

def pad_box(box, W, H, pad):
    bw, bh = box[2] - box[0], box[3] - box[1]
    return (int(max(0, box[0] - pad * bw)), int(max(0, box[1] - pad * bh)),
            int(min(W, box[2] + pad * bw)), int(min(H, box[3] + pad * bh)))


def remove_net(frame, box, width):
    """Paint out thin dark lines (a backstop net) around the pitcher: a
    grayscale closing finds anything dark and at most `width` px across,
    and those pixels are inpainted from their surroundings. Thin dark detail
    on the uniform goes too, which is invisible at sprite size anyway."""
    H, W = frame.shape[:2]
    x0, y0, x1, y1 = pad_box(box, W, H, 0.45)
    region = frame[y0:y1, x0:x1]
    gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * width + 1, 2 * width + 1))
    blackhat = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, k)
    lines = (blackhat > 14).astype(np.uint8) * 255
    lines = cv2.dilate(lines, np.ones((3, 3), np.uint8))
    out = frame.copy()
    out[y0:y1, x0:x1] = cv2.inpaint(region, lines, 3, cv2.INPAINT_TELEA)
    return out


# Joint pairs drawn as thick lines to make the body region.
LIMBS = [(5, 7), (7, 9), (6, 8), (8, 10), (11, 13), (13, 15), (12, 14), (14, 16),
         (5, 6), (11, 12), (5, 11), (6, 12)]


def body_region(kp, shape, body_h, scale=1.0):
    """Where the pitcher can be: thick limbs between his joints, the torso,
    and generous circles for the head (cap), hands (glove) and feet. Used to
    cut away anything SAM grabbed that's nowhere near his skeleton: a fielder
    or sign inside his box, a strip of mound along a net line. With a smaller
    `scale` it is where he surely is, which other players' masks must not
    take away."""
    reg = np.zeros(shape[:2], np.uint8)
    pts = kp[:, :2].astype(np.int32)
    ok = kp[:, 2] > 0.05
    for a, b in LIMBS:
        if ok[a] and ok[b]:
            cv2.line(reg, tuple(int(v) for v in pts[a]), tuple(int(v) for v in pts[b]), 255,
                     max(3, int(0.15 * scale * body_h)))
    torso = [L_SHOULDER, R_SHOULDER, R_HIP, L_HIP]
    if ok[torso].all():
        cv2.fillPoly(reg, [pts[torso]], 255)
    head = [j for j in range(5) if ok[j]]
    if head:
        c = kp[head, :2].mean(0)
        cv2.circle(reg, (int(c[0]), int(c[1])), int(0.095 * scale * body_h), 255, -1)
    for j, r in ((L_WRIST, 0.10), (R_WRIST, 0.10), (L_ANKLE, 0.07), (R_ANKLE, 0.07)):
        if ok[j]:
            cv2.circle(reg, (int(pts[j][0]), int(pts[j][1])), int(r * scale * body_h), 255, -1)
    return reg


def odd(x):
    x = max(1, int(round(x)))
    return x if x % 2 else x + 1


def disk(k):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))


class Segmenter:
    """SAM 2 with the image encoded once per frame, so prompting for the
    pitcher and for every other player near him costs one encoding."""

    def __init__(self, weights, device=None):
        from ultralytics.models.sam import Predictor, SAM2Predictor
        cls = SAM2Predictor if "sam2" in os.path.basename(weights) else Predictor
        overrides = dict(model=weights, conf=0.0, verbose=False, save=False)
        if device:
            overrides["device"] = device
        self.p = cls(overrides=overrides)

    def set_image(self, img):
        self.p.set_image(img)

    def reset(self):
        self.p.reset_image()

    def mask(self, bbox, points=(), labels=None):
        kwargs = dict(bboxes=[[float(v) for v in bbox]])
        if len(points):
            labels = [1] * len(points) if labels is None else list(labels)
            kwargs.update(points=[[[float(x), float(y)] for x, y in points]], labels=[labels])
        res = self.p(**kwargs)[0]
        if res.masks is None or not len(res.masks.data):
            return None
        return (res.masks.data.cpu().numpy()[0] > 0.5).astype(np.uint8)


def keep_region(m, kp, body_h):
    """Where SAM's mask is allowed to be: near his skeleton, plus any thick
    part of the mask solidly attached to his body. The pose model sometimes
    puts both legs' joints on one leg (a big follow-through kick), and the
    other leg must not be cut off for it; a sign, a strip of dirt along a net
    line or a sliver of fielder is thin or detached, and still goes."""
    near = (body_region(kp, m.shape, body_h) > 0).astype(np.uint8)
    core = (body_region(kp, m.shape, body_h, scale=0.55) > 0).astype(np.uint8)
    thick = cv2.morphologyEx(m, cv2.MORPH_OPEN, disk(odd(0.035 * body_h)))
    n, lab = cv2.connectedComponents(thick, connectivity=8)
    attached = np.zeros_like(m)
    for j in range(1, n):
        part = lab == j
        if (core[part]).any():
            attached[part] = 1
    # Grow the attached parts back to the mask's own outline.
    attached = cv2.dilate(attached, disk(odd(0.035 * body_h))) & m
    return near | attached


def grass_pixels(img):
    """Pixels that are plainly grass: saturated green. Nothing on a pitcher
    is, unless his team wears green."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    g = ((hsv[..., 0] >= 33) & (hsv[..., 0] <= 90) & (hsv[..., 1] >= 70) & (hsv[..., 2] >= 50)).astype(np.uint8)
    return cv2.morphologyEx(g, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))


def segment(seg, frame, box, kp, others, body_h, bg_match=None, add=(), remove=(), glove_wrist=L_WRIST,
            cut_grass=False):
    """The pitcher's mask (uint8 0/1, frame-sized).

    1. SAM 2 on a crop around him, prompted with his box and confident joints.
    2. Every other player whose box reaches into the crop (a fielder behind
       him, the catcher) is segmented too and taken away, unless that would
       remove a large part of him (then the other mask is wrong).
    3. Anything far from his skeleton goes (a sign or strip of dirt inside
       his box).
    4. Near his outline, pixels that match the empty background are trimmed
       (`bg_match`, a frame-sized map): scenery touching him, like a number
       on the outfield wall beside his cap.
    5. The outline is cleaned and smoothed (`refine_mask`).

    `add` / `remove` are extra points (frame pixels) the user marked as him /
    not him (--add-point / --remove-point). With `cut_grass`, grass showing
    through a gap the mask closed over (between his glove and his chest, his
    arm and his side) is cut out at the end (--cut-grass)."""
    H, W = frame.shape[:2]
    bw, bh = box[2] - box[0], box[3] - box[1]
    cx0, cy0, cx1, cy1 = pad_box(box, W, H, 0.35)
    # A part marked as him (--add-point) can lie outside the box the pose
    # model drew (a kicked-back leg it left out): widen the crop to take it in.
    for px, py in add:
        r = int(0.2 * body_h)
        cx0, cy0 = max(0, min(cx0, int(px) - r)), max(0, min(cy0, int(py) - r))
        cx1, cy1 = min(W, max(cx1, int(px) + r)), min(H, max(cy1, int(py) + r))
    crop = frame[cy0:cy1, cx0:cx1]
    seg.set_image(crop)
    try:
        pb = [box[0] - cx0 - 0.04 * bw, box[1] - cy0 - 0.04 * bh, box[2] - cx0 + 0.04 * bw, box[3] - cy0 + 0.04 * bh]
        extra = [np.array(p) - [cx0, cy0] for p in list(add) + list(remove)]
        extra_labels = [1] * len(add) + [0] * len(remove)

        def prompt(pts):
            pts = list(pts) + extra
            return seg.mask(pb, pts, [1] * (len(pts) - len(extra)) + extra_labels)

        m = prompt(kp[kp[:, 2] > 0.5, :2] - [cx0, cy0])
        # Again with only the head, shoulders and hips: in an odd pose (a big
        # follow-through kick) the pose model can put a leg's joints on the
        # other leg or on empty grass, and that prompt loses the real leg.
        steady = [0, L_SHOULDER, R_SHOULDER, L_HIP, R_HIP]
        sk = kp[steady]
        m2 = prompt(sk[sk[:, 2] > 0.5, :2] - [cx0, cy0])
        if m is None and m2 is None:
            return np.zeros((H, W), np.uint8)
        m = m2 if m is None else (m if m2 is None else m | m2)
        local = kp.copy()
        local[:, :2] -= [cx0, cy0]
        # His limbs, hands (glove), head and feet: another player's mask may
        # overlap these (a fielder's glove right behind his), so it only
        # removes pixels in the gaps around him.
        surely_him = (body_region(local, m.shape, body_h, scale=0.55) > 0).astype(np.uint8)
        # Other players near him: segmented first, so the glove-hand pass
        # below can't hand him a fielder's glove.
        other_masks = []
        for obox, okp in others:
            if obox[2] < cx0 or obox[0] > cx1 or obox[3] < cy0 or obox[1] > cy1:
                continue
            ob = [max(0, obox[0] - cx0), max(0, obox[1] - cy0), min(cx1 - cx0, obox[2] - cx0), min(cy1 - cy0, obox[3] - cy0)]
            pts = okp[okp[:, 2] > 0.5, :2] - [cx0, cy0]
            pts = pts[(pts[:, 0] >= 0) & (pts[:, 1] >= 0) & (pts[:, 0] < cx1 - cx0) & (pts[:, 1] < cy1 - cy0)]
            om = seg.mask(ob, pts)
            if om is not None:
                other_masks.append(om)
        not_others = np.ones_like(m)
        for om in other_masks:
            not_others &= 1 - om
        # The glove hand again, with a small box around it: a dark glove held
        # against a busy crowd or a dark wall gets left out of the whole-body
        # mask, but comes back when asked about on its own. Kept only if it
        # touches him, is no bigger than a glove, isn't near-white (a base or
        # the rubber right behind it), isn't another player's and isn't
        # mostly empty background. A fielder's glove held right against his
        # hands can still get in: mark it with --remove-point.
        touching = cv2.dilate(m, np.ones((5, 5), np.uint8))
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        not_white = ~((hsv[..., 1] < 45) & (hsv[..., 2] > 185))
        # Saturated green only: a light grey glove lit by the sun off the
        # grass is tinted green too, but nowhere near as strongly.
        grass = ((hsv[..., 0] >= 35) & (hsv[..., 0] <= 85) & (hsv[..., 1] > 60) & (hsv[..., 2] > 40)).astype(np.float32)
        scenery = bg_match[cy0:cy1, cx0:cx1] if bg_match is not None else np.zeros_like(m)
        glove_elbow = L_ELBOW if glove_wrist == L_WRIST else R_ELBOW
        wx, wy, wc = local[glove_wrist]
        centres = []
        if wc >= 0.3:
            centres.append((wx, wy))
            ex, ey, ec = local[glove_elbow]
            if ec >= 0.3 and np.hypot(wx - ex, wy - ey) > 1:
                # The glove sits on the hand, past the wrist joint.
                u = np.array([wx - ex, wy - ey]) / np.hypot(wx - ex, wy - ey)
                centres.append(tuple(np.array([wx, wy]) + u * 0.07 * body_h))
        for gx, gy in centres:
            r = 0.12 * body_h
            hm = seg.mask([gx - r, gy - r, gx + r, gy + r], [[gx, gy]])
            if hm is None:
                continue
            zone = np.zeros_like(m)
            cv2.circle(zone, (int(gx), int(gy)), int(0.15 * body_h), 1, -1)
            extra = hm & zone & (1 - m) & not_white.astype(np.uint8) & not_others
            # Only thick parts: a glove is; the edge of a base or the rubber
            # behind his hand is a thin strip.
            k = disk(odd(0.025 * body_h))
            extra = cv2.dilate(cv2.morphologyEx(extra, cv2.MORPH_OPEN, k), k) & extra
            if not extra.any() or extra.sum() > 0.035 * body_h * body_h:
                continue
            for x, y in remove:  # never what the user marked as not him
                cv2.circle(extra, (int(x - cx0), int(y - cy0)), int(0.06 * body_h), 0, -1)
            n, lab = cv2.connectedComponents(extra, connectivity=8)
            for c in range(1, n):
                part = lab == c
                # Scenery that never moves (a scoreboard panel behind his
                # hand) matches the empty background; his glove doesn't. Nor
                # is a glove the colour of grass (a patch of outfield seen
                # through the gap between his glove and his body is).
                if touching[part].any() and scenery[part].mean() < 0.5 and grass[part].mean() < 0.4:
                    m[part] = 1
            touching = cv2.dilate(m, np.ones((5, 5), np.uint8))
        # What the user marked as him (--add-point): cut out whatever is under
        # the point on its own, as for the glove above, and attach it. A point
        # added to the whole-body prompt alone often isn't enough.
        near_him = cv2.dilate(m, disk(odd(0.02 * body_h)))
        for px, py in add:
            lx, ly = px - cx0, py - cy0
            r = 0.12 * body_h
            # --remove-points near it are negative prompts, and stay out: a
            # leg recovered against the wall shouldn't bring the wall with it.
            negs = [(x - cx0, y - cy0) for x, y in remove if abs(x - px) < 2 * r and abs(y - py) < 2 * r]
            am = seg.mask([lx - r, ly - r, lx + r, ly + r], [(lx, ly)] + negs, [1] + [0] * len(negs))
            if am is None:
                continue
            zone = np.zeros_like(m)
            cv2.circle(zone, (int(lx), int(ly)), int(0.16 * body_h), 1, -1)
            for x, y in negs:
                cv2.circle(zone, (int(x), int(y)), int(0.06 * body_h), 0, -1)
            extra = am & zone & (1 - m)
            n, lab = cv2.connectedComponents(extra, connectivity=8)
            for c in range(1, n):
                part = lab == c
                inside = 0 <= int(ly) < part.shape[0] and 0 <= int(lx) < part.shape[1] and part[int(ly), int(lx)]
                if near_him[part].any() or inside:
                    m[part] = 1
        # What the user marked as not him (--remove-point) and is touching
        # him (something falling past his leg, dirt seen through a gap):
        # cut out whatever is under the point on its own and take it away.
        cut_away = np.zeros_like(m)
        for px, py in remove:
            lx, ly = px - cx0, py - cy0
            r = 0.05 * body_h
            rm = seg.mask([lx - r, ly - r, lx + r, ly + r], [[lx, ly]])
            if rm is None:
                continue
            zone = np.zeros_like(m)
            cv2.circle(zone, (int(lx), int(ly)), int(0.07 * body_h), 1, -1)
            cut_away |= rm & zone
        for om in other_masks:
            take = om & (1 - surely_him)
            if (m & take).sum() < 0.15 * m.sum():
                m &= 1 - take
    finally:
        seg.reset()
    allowed = keep_region(m, local, body_h)
    for x, y in add:  # what the user marked as him stays
        cv2.circle(allowed, (int(x - cx0), int(y - cy0)), int(0.16 * body_h), 1, -1)
    m &= allowed
    if cut_away.sum() < 0.05 * m.sum():
        m &= 1 - cut_away
    for x, y in remove:
        n, lab = cv2.connectedComponents(m, connectivity=8)
        j = lab[int(np.clip(y - cy0, 0, m.shape[0] - 1)), int(np.clip(x - cx0, 0, m.shape[1] - 1))]
        if j and (lab == j).sum() < 0.5 * m.sum():  # a separate blob: drop it outright
            m[lab == j] = 0
    if bg_match is not None:
        band = m & (1 - cv2.erode(m, disk(odd(0.07 * body_h))))
        # Not around his hands (a dark glove against a dark wall or
        # scoreboard looks like empty background but is him), not around his
        # head (a navy cap against a dark green wall: trimmed, its crown comes
        # out ragged), and not along his arms and legs (a bare forearm
        # crossing tan infield dirt does too, and trimming it cuts the arm in
        # two).
        keep = np.zeros_like(m)
        for j in (L_WRIST, R_WRIST):
            if local[j, 2] > 0.05:
                cv2.circle(keep, (int(local[j, 0]), int(local[j, 1])), int(0.13 * body_h), 1, -1)
        head = local[:5][local[:5, 2] > 0.3]  # nose, eyes, ears
        if len(head):
            hx, hy = head[:, :2].mean(axis=0)
            cv2.circle(keep, (int(hx), int(hy - 0.03 * body_h)), int(0.1 * body_h), 1, -1)
        for a, b in LIMBS[:8]:  # upper arms, forearms, thighs, shins
            if local[a, 2] > 0.05 and local[b, 2] > 0.05:
                cv2.line(keep, (int(local[a, 0]), int(local[a, 1])), (int(local[b, 0]), int(local[b, 1])),
                         1, max(3, int(0.06 * body_h)))
        trim = band & bg_match[cy0:cy1, cx0:cx1] & (1 - keep)
        if trim.sum() < 0.12 * m.sum():
            m &= 1 - trim
    m = refine_mask(m, body_h, drop=grass_pixels(crop) if cut_grass else None)
    full = np.zeros((H, W), np.uint8)
    full[cy0:cy1, cx0:cx1] = m
    return full


def refine_mask(m, body_h, drop=None):
    """Clean a binary mask: strip specks and thin strands (net lines, a
    sliver of a fielder), keep the body and anything sizeable next to it
    (a glove), close the notches a net leaves in the outline, fill pinholes,
    take away `drop` (grass, see `grass_pixels`), and smooth the outline."""
    m = (m > 0).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, disk(odd(0.010 * body_h)))
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    if n > 1:
        areas = st[1:, cv2.CC_STAT_AREA]
        big = 1 + int(np.argmax(areas))
        near = cv2.dilate((lab == big).astype(np.uint8), disk(odd(0.03 * body_h)))
        keep = np.zeros_like(m)
        for j in range(1, n):
            if j == big or (areas[j - 1] > 0.01 * areas[big - 1] and near[lab == j].any()):
                keep[lab == j] = 1
        m = keep
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, disk(odd(0.012 * body_h)))
    inv = (1 - m).astype(np.uint8)
    n2, lab2, st2, _ = cv2.connectedComponentsWithStats(inv, connectivity=4)
    for j in range(1, n2):
        x, y, w, h, a = st2[j]
        if a < 0.0008 * body_h * body_h and x > 0 and y > 0 and x + w < m.shape[1] and y + h < m.shape[0]:
            m[lab2 == j] = 1
    if drop is not None:
        m &= 1 - drop
        # What the cut leaves hanging on by a thread (a sliver of arm edge).
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, disk(odd(0.006 * body_h)))
        n, lab, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
        if n > 2:
            big = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
            near = cv2.dilate((lab == big).astype(np.uint8), disk(odd(0.03 * body_h)))
            for j in range(1, n):
                if j != big and not (st[j, cv2.CC_STAT_AREA] > 0.01 * st[big, cv2.CC_STAT_AREA] and near[lab == j].any()):
                    m[lab == j] = 0
    smooth = cv2.GaussianBlur(m.astype(np.float32), (0, 0), max(0.8, 0.004 * body_h))
    return (smooth > 0.5).astype(np.uint8)


def background_model(frames, cams, boxes, max_frames=40):
    """The empty scene in first-frame coordinates: the per-pixel median of
    the (downscaled) frames, each warped by its camera transform, with the
    pitcher's box left out. NaN where he never moved out of the way."""
    h, w = frames[0].shape[:2]
    pick = np.linspace(0, len(frames) - 1, min(max_frames, len(frames))).round().astype(int)
    stack = np.full((len(pick), h, w, 3), np.nan, np.float32)
    for n, i in enumerate(pick):
        f = frames[i].astype(np.float32)
        b = boxes[i]
        bw, bh = b[2] - b[0], b[3] - b[1]
        x0, y0 = int(max(0, b[0] - 0.05 * bw)), int(max(0, b[1] - 0.05 * bh))
        x1, y1 = int(min(w, b[2] + 0.05 * bw)), int(min(h, b[3] + 0.05 * bh))
        valid = np.ones((h, w), np.float32)
        valid[y0:y1, x0:x1] = 0
        wf = cv2.warpAffine(f, cams[i][:2], (w, h), flags=cv2.INTER_LINEAR, borderValue=0)
        wv = cv2.warpAffine(valid, cams[i][:2], (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
        wf[wv < 0.5] = np.nan
        stack[n] = wf
    count = np.isfinite(stack[..., 0]).sum(0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # pixels he never left
        bg = np.nanmedian(stack, axis=0)
    bg[count < 3] = np.nan
    return bg


def background_match(frame_small, cam, bg, to_small, full_size, tol=14):
    """Frame-sized (full resolution) 0/1 map of pixels that look like the
    empty scene: the background model is warped into this frame and compared
    at the tracking resolution."""
    h, w = frame_small.shape[:2]
    inv = np.linalg.inv(cam)
    bgf = cv2.warpAffine(np.nan_to_num(bg, nan=-1000.0), inv[:2], (w, h), flags=cv2.INTER_LINEAR,
                         borderValue=(-1000, -1000, -1000))
    f = cv2.GaussianBlur(frame_small.astype(np.float32), (3, 3), 0)
    bgb = cv2.GaussianBlur(bgf, (3, 3), 0)
    diff = np.abs(f - bgb).mean(axis=2)
    match = ((diff < tol) & (bgf.min(axis=2) >= 0)).astype(np.uint8)
    return cv2.warpAffine(match, to_small[:2], full_size, flags=cv2.WARP_INVERSE_MAP | cv2.INTER_NEAREST)


def ball_candidates(small, i):
    """Small white blobs in frame i that are new relative to both neighbours:
    a ball in flight (or a speck of something else moving fast)."""
    f = small[i].astype(np.int16)
    hsv = cv2.cvtColor(small[i], cv2.COLOR_BGR2HSV)
    white = (hsv[..., 1] < 70) & (hsv[..., 2] > 170)
    d1 = np.abs(f - small[i - 1].astype(np.int16)).max(-1)
    d2 = np.abs(f - small[i + 1].astype(np.int16)).max(-1) if i + 1 < len(small) else d1
    c = (white & (d1 > 40) & (d2 > 40)).astype(np.uint8)
    n, _, st, cen = cv2.connectedComponentsWithStats(c, connectivity=8)
    out = []
    for j in range(1, n):
        a, w, h = st[j, cv2.CC_STAT_AREA], st[j, cv2.CC_STAT_WIDTH], st[j, cv2.CC_STAT_HEIGHT]
        if a >= 4 and max(w, h) <= 3 * min(w, h) + 2:
            out.append((float(cen[j][0]), float(cen[j][1]), float(a)))
    return out


def track_ball(small, kps, boxes, release, throws):
    """Where the pitched ball is in each frame after release (analysis
    pixels): {frame: (x, y, radius)}. Starts from the white blob nearest his
    throwing hand at release and follows it frame to frame, predicting where
    it goes next. Frames where it can't be seen (in front of his white
    jersey) are skipped, not guessed."""
    wrist = R_WRIST if throws == "R" else L_WRIST
    bh = float(boxes[0][3] - boxes[0][1])  # standing, in the set position
    ball_area = np.pi * (0.019 * bh) ** 2  # a ball is ~1/26 of a pitcher's height across
    max_area = 5 * ball_area
    hand = kps[release][wrist, :2]
    found, path = {}, []
    for i in range(release, min(release + 3, len(small))):
        c = [b for b in ball_candidates(small, i) if 0.3 * ball_area <= b[2] <= max_area]
        c = [b for b in c if np.hypot(b[0] - hand[0], b[1] - hand[1]) < 0.15 * bh]
        if c:
            b = min(c, key=lambda b: np.hypot(b[0] - hand[0], b[1] - hand[1]))
            found[i] = b
            path.append((i, b))
            break
    if not path:
        return {}
    missed = 0
    for i in range(path[-1][0] + 1, len(small)):
        (i1, b1) = path[-1]
        if len(path) > 1:
            (i0, b0) = path[-2]
            v = (np.array(b1[:2]) - b0[:2]) / (i1 - i0)
        else:
            v = np.zeros(2)
        guess = np.array(b1[:2]) + v * (i - i1)
        # It speeds up on screen as it comes toward the camera.
        reach = max(0.06 * bh, 1.2 * np.hypot(*v) * (i - i1))
        size = np.median([b[2] for _, b in path[-3:]])  # it grows as it comes toward the camera
        c = [b for b in ball_candidates(small, i)
             if 0.4 * size <= b[2] <= min(3 * size, max_area)
             and np.hypot(b[0] - guess[0], b[1] - guess[1]) < reach]
        if c:
            b = min(c, key=lambda b: np.hypot(b[0] - guess[0], b[1] - guess[1]))
            found[i] = b
            path.append((i, b))
            missed = 0
        else:
            missed += 1
            if missed > 4:
                break
    return {i: (x, y, np.sqrt(a / np.pi)) for i, (x, y, a) in found.items()}


def cut_strip(frame, mask, rect, body_h):
    """Drop the thin white strip of scenery inside `rect` (x0, y0, x1, y1 in
    this frame's pixels) from his mask: white mask pixels there that aren't
    part of something at least ~4% of his height tall (his legs are; a base
    seen edge-on behind his knee isn't). Non-white parts (an arm, the glove)
    are left alone."""
    H, W = mask.shape
    L = odd(0.045 * body_h)
    x0, y0, x1, y1 = (int(round(v)) for v in rect)
    x0, x1 = max(0, x0), min(W, x1)
    y0, y1 = max(0, y0), min(H, y1)
    if x1 <= x0 or y1 <= y0:
        return mask
    ty0, ty1 = max(0, y0 - L), min(H, y1 + L)
    sub = mask[ty0:ty1, x0:x1]
    tall = cv2.morphologyEx(sub, cv2.MORPH_OPEN, np.ones((L, 1), np.uint8))
    hsv = cv2.cvtColor(frame[ty0:ty1, x0:x1], cv2.COLOR_BGR2HSV)
    white = (hsv[..., 1] < 60) & (hsv[..., 2] > 150)
    drop = (sub == 1) & (tall == 0) & white
    drop[:y0 - ty0] = False
    drop[y1 - ty0:] = False
    if drop.any():
        mask = mask.copy()
        mask[ty0:ty1, x0:x1][drop] = 0
    return mask


def erase_ball(frame, mask, xy, r):
    """Take the ball out of a cut-out: where it sticks out past his outline
    it is dropped from the mask; where it is in front of him it is painted
    over from the pixels around it."""
    R = int(np.ceil(r * 1.6 + 2))
    d = np.zeros_like(mask)
    cv2.circle(d, (int(round(xy[0])), int(round(xy[1]))), R, 1, -1)
    if not (d & mask).any():
        return frame, mask
    rest = mask & (1 - d)
    inside = cv2.morphologyEx(rest, cv2.MORPH_CLOSE, disk(odd(2.2 * R))) & d
    mask = mask.copy()
    mask[(d == 1) & (inside == 0)] = 0
    if inside.any():
        x0, y0 = max(0, int(xy[0]) - 4 * R), max(0, int(xy[1]) - 4 * R)
        x1, y1 = min(frame.shape[1], int(xy[0]) + 4 * R), min(frame.shape[0], int(xy[1]) + 4 * R)
        frame = frame.copy()
        frame[y0:y1, x0:x1] = cv2.inpaint(frame[y0:y1, x0:x1], (inside[y0:y1, x0:x1] * 255).astype(np.uint8),
                                          3, cv2.INPAINT_TELEA)
    return frame, mask


def decontaminate(frame, m, body_h):
    """Colours for the outline taken from inside the pitcher, so the soft
    edge left after shrinking carries his colours and not the grass, crowd
    or sky behind him (which shows up as a light or coloured fringe on the
    game's black background). Returns (recoloured frame, alpha core)."""
    e = max(1, int(round(0.004 * body_h)))
    core = cv2.erode(m, disk(2 * e + 1))
    band = cv2.dilate(m, disk(2 * e + 9)) & (1 - core)
    return cv2.inpaint(frame, band * 255, 5, cv2.INPAINT_TELEA), core


def cutout_to_game(frame, mask, cam, scale, body_h, despill="none"):
    """Warp a cut-out into first-frame coordinates, shrink it to game size
    and tidy the edge. Returns the RGBA sprite (tight-cropped) and its
    top-left in game px (same coordinate system for every frame)."""
    ys, xs = np.nonzero(mask)
    pad = int(0.03 * body_h) + 8
    px0, py0 = max(0, xs.min() - pad), max(0, ys.min() - pad)
    px1, py1 = min(mask.shape[1], xs.max() + pad + 1), min(mask.shape[0], ys.max() + pad + 1)
    region, core = decontaminate(frame[py0:py1, px0:px1], mask[py0:py1, px0:px1], body_h)
    rgb = region[..., ::-1].astype(np.float32)  # OpenCV frames are BGR
    a = cv2.GaussianBlur(core.astype(np.float32), (0, 0), 0.6)
    prem = np.dstack([rgb * a[..., None], a * 255.0])  # premultiplied so edges don't go dark

    corners = np.array([[px0, py0], [px1, py0], [px0, py1], [px1, py1]], np.float64)
    wc = apply(cam, corners)
    wx0, wy0 = np.floor(wc.min(0)).astype(int)
    wx1, wy1 = np.ceil(wc.max(0)).astype(int)
    t = np.array([[1, 0, -wx0], [0, 1, -wy0], [0, 0, 1]], np.float64) @ cam @ \
        np.array([[1, 0, px0], [0, 1, py0], [0, 0, 1]], np.float64)
    warped = cv2.warpAffine(prem, t[:2], (int(wx1 - wx0), int(wy1 - wy0)), flags=cv2.INTER_LINEAR,
                            borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    gw, gh = max(1, round(warped.shape[1] * scale)), max(1, round(warped.shape[0] * scale))
    small = cv2.resize(warped, (gw, gh), interpolation=cv2.INTER_AREA)
    alpha = np.clip(small[..., 3] / 255.0, 0, 1)
    rgb = small[..., :3] / np.maximum(alpha[..., None], 1e-6)
    if despill == "green":
        # A limb moving fast is smeared with the grass behind it. Nothing
        # on him should be greener than the mean of its red and blue.
        rgb[..., 1] = np.minimum(rgb[..., 1], 0.5 * (rgb[..., 0] + rgb[..., 2]))
    # A crisp outline with about a pixel of anti-aliasing, like the hand-cut
    # sets, instead of a wide soft fade that reads as a halo.
    alpha = np.clip((alpha - 0.2) / 0.6, 0, 1)
    alpha[alpha < 0.06] = 0
    sprite = np.dstack([np.clip(rgb, 0, 255), alpha * 255]).astype(np.uint8)
    solid = (sprite[..., 3] > 76).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(solid, connectivity=8)
    if n > 1:  # specks at game size
        big = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
        for j in range(1, n):
            if j != big and st[j, cv2.CC_STAT_AREA] < 8:
                sprite[lab == j] = 0
    near = cv2.dilate((sprite[..., 3] > 76).astype(np.uint8), np.ones((3, 3), np.uint8))
    sprite[near == 0] = 0  # faint pixels not touching a solid one
    ys, xs = np.nonzero(sprite[..., 3])
    x0, y0, x1, y1 = xs.min(), ys.min(), xs.max() + 1, ys.max() + 1
    return sprite[y0:y1, x0:x1].copy(), (wx0 * scale + x0, wy0 * scale + y0)


# ------------------------------------------------------------- outputs

# How the hand-made sets pace a delivery, which reads as smooth motion at
# game speed (real-video timing doesn't: a quick leg lift flashes by and the
# follow-through drags on long after the ball has left):
#   - the set position is held (--hold-ms);
#   - each sprite after that is up a little shorter than the one before, as
#     the arm speeds up: the first lasts about 3x as long as the last;
#   - the release sprite comes up exactly at --windup-ms, as the ball
#     appears at its hand, and is up only --release-ms;
#   - the follow-through sprites flash by (--follow-ms each) and the last
#     sprite, the finish, is held.
PRE_RELEASE_TAPER = 0.35


def timeline(n, release_k, windup_ms, hold_ms, release_ms, follow_ms):
    """Game ms at which each of the `n` sprites comes up."""
    if release_k < 1:
        sys.exit("release can't be the first sprite; start the clip earlier")
    pre = release_k - 1  # sprites between the set position and release
    if windup_ms - hold_ms < 10 * pre:
        sys.exit(f"--windup-ms {windup_ms} leaves too little time for {pre} sprites before release")
    starts = [0.0]
    if pre:
        w = np.linspace(1.0, PRE_RELEASE_TAPER, pre)
        t = float(hold_ms)
        for d in w / w.sum() * (windup_ms - hold_ms):
            starts.append(t)
            t += d
    starts.append(float(windup_ms))
    t = float(windup_ms + release_ms)
    for _ in range(release_k + 1, n):
        starts.append(t)
        t += follow_ms
    return [int(round(v)) for v in starts]


def video_timeline(video_times, release_k, windup_ms, slowmo):
    """Game ms at which each sprite comes up, at the speed of the real
    delivery: the release sprite at `windup_ms`, the others as far before or
    after it as they are in the video (divided by `slowmo`). Sprite 1, the
    set position, is up from 0."""
    t = np.asarray(video_times, float).copy()
    if len(t) > 8:
        # Frame times from a screen recording jitter by several ms around the
        # video's real, even frame rate; shown as they are, sprites would be
        # up for 9 ms then 30 ms and the motion would judder. A short moving
        # average evens that out and keeps real gaps (dropped frames).
        pad = np.pad(t[1:], 2, mode="reflect", reflect_type="odd")
        t[1:] = np.convolve(pad, np.ones(5) / 5, mode="valid")
    starts = [0] + [int(round(windup_ms + (tk - t[release_k]) * 1000.0 / slowmo)) for tk in t[1:]]
    for k in range(1, len(starts)):  # strictly increasing
        starts[k] = max(starts[k], starts[k - 1] + 1)
    return starts


def hand_tip(sprite, wrist, shoulder, height):
    """Where the ball is in the release sprite: the far end of the throwing
    hand, i.e. the opaque pixels near the wrist that reach furthest along the
    arm, a ball's radius back from the outline. Falls back to the wrist."""
    ys, xs = np.nonzero(sprite[..., 3] > 128)
    wrist, shoulder = np.asarray(wrist, float), np.asarray(shoulder, float)
    u = wrist - shoulder
    if np.linalg.norm(u) < 1e-6 or not len(xs):
        return tuple(wrist)
    u /= np.linalg.norm(u)
    d = np.stack([xs - wrist[0], ys - wrist[1]], 1)
    near = np.hypot(d[:, 0], d[:, 1]) <= 0.08 * height
    if not near.any():
        return tuple(wrist)
    proj = d[near] @ u
    if proj.max() <= 0:
        return tuple(wrist)
    far = proj >= proj.max() - 0.03 * height
    tip = np.stack([xs[near][far], ys[near][far]], 1).mean(0) - u * 0.012 * height
    return tuple(ball_near(sprite, tip, height) or tip)


def ball_near(sprite, point, height):
    """Centre of the baseball if it shows in the sprite near `point`: a few
    near-white pixels (bright, unsaturated) within a hand's length."""
    rgb = sprite[..., :3].astype(np.float32)
    hi, lo = rgb.max(2), rgb.min(2)
    white = (sprite[..., 3] > 128) & (lo > 185) & (hi - lo < 45)
    ys, xs = np.nonzero(white)
    if not len(xs):
        return None
    close = np.hypot(xs - point[0], ys - point[1]) <= 0.045 * height
    if close.sum() < 3:
        return None
    return float(xs[close].mean()), float(ys[close].mean())


def signed(v):
    return f" + {v}" if v >= 0 else f" - {-v}"


def write_snippet(path, source, throws, windup_ms, n, timeline_rows, release_xy, sprite1_size, name, yaw):
    w1, h1 = sprite1_size
    x_anchor = X_CENTRE_FROM_MID - w1 // 2
    y_anchor = FEET_BELOW_THIRD - h1
    rx, ry = release_xy
    lines = [
        f"# Generated by tools/make_pitcher_sprites.py from {source}, throws {throws}.",
        f"# Sprites: assets/images/{name}/1.png .. {n}.png. The release sprite comes up at",
        "# windup_time, as the ball appears at its hand.",
        f"# Camera estimated {yaw:.0f} deg off the line to home plate.",
        "",
        "# In __init__, the first three arguments to super().__init__():",
        f"        super().__init__((screen.get_width() / 2){signed(x_anchor)},",
        f"                         (screen.get_height() / 3){signed(y_anchor)},",
        f"                         pygame.Vector2((screen.get_width() / 2){signed(x_anchor + rx)}, "
        f"(screen.get_height() / 3){signed(y_anchor + ry)}),",
        "                         screen, <name>,",
        f"                         {windup_ms},  # windup_time: the release sprite comes up at this ms",
        "                         ...)",
        f"        self.load_img(loadfunc, 'assets/images/{name}/', {n})",
        "",
        "    # (shown until this many ms after the pitch starts, sprite, xoffset, yoffset);",
        "    # the last sprite has None and stays up.",
        "    SPRITE_TIMELINE = [",
    ]
    for until, k, dx, dy in timeline_rows:
        lines.append(f"        ({until}, {k}, {dx}, {dy}),")
    lines += [
        "    ]",
        "",
        "    def draw_pitcher(self, start_time, current_time):",
        "        elapsed = current_time - start_time",
        "        for until_ms, frame, dx, dy in self.SPRITE_TIMELINE:",
        "            if until_ms is None or elapsed <= until_ms:",
        "                self.draw(self.screen, frame, dx, dy)",
        "                return",
        "",
    ]
    with open(path, "w") as f:
        f.write("\n".join(lines))


def write_sheet(path, sprites, rows, release_k):
    from PIL import Image, ImageDraw
    z = 3
    pad = 8
    cells = []
    for i, s in enumerate(sprites):
        im = Image.fromarray(s, "RGBA")
        cells.append(im.resize((im.width * z, im.height * z), Image.NEAREST))
    H = max(c.height for c in cells) + 40
    W = sum(c.width + pad for c in cells) + pad
    sheet = Image.new("RGBA", (W, H), (0, 0, 0, 255))  # the game draws pitchers on black
    d = ImageDraw.Draw(sheet)
    x = pad
    for i, c in enumerate(cells):
        sheet.alpha_composite(c, (x, H - 40 - c.height))
        start = 0 if i == 0 else rows[i - 1][0]
        until = rows[i][0]
        label = f"{i + 1}  {start}-{until if until is not None else '...'}ms"
        d.text((x, H - 36), label, fill="white")
        d.text((x, H - 22), f"({rows[i][2]}, {rows[i][3]})", fill=(220, 220, 220))
        if i == release_k:
            d.rectangle([x - 3, 2, x + c.width + 2, H - 40], outline=(255, 70, 70), width=2)
            d.text((x, 4), "release", fill=(255, 90, 90))
        x += c.width + pad
    sheet.save(path)


def write_preview(path, sprites, rows, release_xy, windup_ms):
    """The animation the way draw_pitcher plays it, 3x, at 50 fps."""
    from PIL import Image, ImageDraw
    rects = [(dx, dy, dx + s.shape[1], dy + s.shape[0]) for s, (_, _, dx, dy) in zip(sprites, rows)]
    x0 = min(r[0] for r in rects) - 20
    y0 = min(r[1] for r in rects) - 20
    x1 = max(r[2] for r in rects) + 20
    y1 = max(r[3] for r in rects) + 20
    W, H = x1 - x0, y1 - y0
    z = 3
    ims = [Image.fromarray(s, "RGBA") for s in sprites]
    end = (rows[-2][0] if len(rows) > 1 else 0) + 500
    frames = []
    for t in range(0, end, 20):
        k = next(i for i, r in enumerate(rows) if r[0] is None or t <= r[0])
        canvas = Image.new("RGBA", (W, H), (0, 0, 0, 255))  # the game draws pitchers on black
        dd = ImageDraw.Draw(canvas)
        canvas.alpha_composite(ims[k], (rows[k][2] - x0, rows[k][3] - y0))
        if windup_ms <= t < windup_ms + 70:
            bx, by = release_xy[0] - x0, release_xy[1] - y0
            dd.ellipse([bx - 2, by - 2, bx + 2, by + 2], fill="white", outline="gray")
        dd.text((3, 2), f"{t}ms", fill="white")
        frames.append(canvas.resize((W * z, H * z), Image.NEAREST).convert("P", palette=Image.ADAPTIVE))
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=20, loop=0)


def write_debug(path, frames, boxes, kps, masks):
    from PIL import Image
    tiles = []
    for f, b, k, m in zip(frames, boxes, kps, masks):
        v = f.copy()
        tint = v.copy()
        tint[m > 0] = (0.5 * tint[m > 0] + [0, 120, 0]).astype(np.uint8)
        v = tint
        cv2.rectangle(v, (int(b[0]), int(b[1])), (int(b[2]), int(b[3])), (0, 255, 255), 3)
        for x, y, c in k:
            if c > 0.5:
                cv2.circle(v, (int(x), int(y)), 8, (0, 0, 255), -1)
        bw, bh = b[2] - b[0], b[3] - b[1]
        x0, y0 = int(max(0, b[0] - 0.3 * bw)), int(max(0, b[1] - 0.2 * bh))
        x1, y1 = int(min(v.shape[1], b[2] + 0.3 * bw)), int(min(v.shape[0], b[3] + 0.2 * bh))
        t = cv2.cvtColor(v[y0:y1, x0:x1], cv2.COLOR_BGR2RGB)
        t = cv2.resize(t, (int(t.shape[1] * 360 / t.shape[0]), 360))
        tiles.append(Image.fromarray(t))
    sheet = Image.new("RGB", (sum(t.width for t in tiles), 360))
    x = 0
    for t in tiles:
        sheet.paste(t, (x, 0))
        x += t.width
    sheet.save(path)


# ------------------------------------------------------------- main

def retime(args):
    """Redo only the timing of the build in --out, from its sprites.json."""
    from PIL import Image
    path = os.path.join(args.out, "sprites.json")
    if not os.path.exists(path):
        sys.exit(f"--retime: no sprites.json in {args.out}")
    with open(path) as f:
        meta = json.load(f)
    frames = meta["frames"]
    n, release_k = len(frames), meta["release_sprite"] - 1
    if args.timing == "video":
        starts = video_timeline([fr["video_time"] for fr in frames], release_k, args.windup_ms, args.slowmo)
    else:
        starts = timeline(n, release_k, args.windup_ms, args.hold_ms, args.release_ms, args.follow_ms)
    rows = [(starts[k + 1] if k + 1 < n else None, k + 1, *frames[k]["offset"]) for k in range(n)]
    sprites = [np.array(Image.open(os.path.join(args.out, f"{k + 1}.png")).convert("RGBA")) for k in range(n)]
    release_xy = tuple(meta["release_point_from_sprite1"])
    name = os.path.basename(os.path.normpath(args.out)).lower()
    source = f"{os.path.basename(meta['video'])} ({meta['start']:g}-{meta['end'] if meta['end'] is not None else 'end'}s)"
    write_snippet(os.path.join(args.out, "draw_pitcher.txt"), source, meta["throws"], args.windup_ms, n, rows,
                  release_xy, (sprites[0].shape[1], sprites[0].shape[0]), name, meta.get("camera_yaw_deg", 0.0))
    write_sheet(os.path.join(args.out, "sheet.png"), sprites, rows, release_k)
    write_preview(os.path.join(args.out, "preview.gif"), sprites, rows, release_xy, args.windup_ms)
    meta.pop("pace_vs_real_time", None)
    meta.update(windup_ms=args.windup_ms, timing=args.timing, slowmo=args.slowmo,
                hold_ms=args.hold_ms, release_ms=args.release_ms, follow_ms=args.follow_ms)
    for k, fr in enumerate(frames):
        fr["start_ms"], fr["until_ms"] = starts[k], rows[k][0]
    with open(path, "w") as f:
        json.dump(meta, f, indent=2)
    print(f"retimed {n} sprites in {args.out}: release sprite {release_k + 1} at {args.windup_ms} ms")


def main(argv=None):
    args = parse_args(argv)
    if args.retime:
        return retime(args)
    if not args.video or not args.throws:
        sys.exit("needs the clip and --throws (or --retime to redo an existing build's timing)")
    from PIL import Image
    try:
        from ultralytics import YOLO
    except ImportError:
        sys.exit("needs ultralytics: uv run --with ultralytics python -m tools.make_pitcher_sprites ...")

    os.makedirs(args.out, exist_ok=True)
    os.makedirs(args.weights_dir, exist_ok=True)
    name = os.path.basename(os.path.normpath(args.out)).lower()

    print(f"reading {args.video} {args.start:g}-{args.end if args.end is not None else 'end'}s")
    times, src_idx, small, full_shape = read_clip(args.video, args.start, args.end, args.analysis_width)
    k_small = args.analysis_width / full_shape[1]
    if args.crop:
        cx, cy, cw, ch = args.crop
        sx, sy, sw, sh = [int(round(v * k_small)) for v in (cx, cy, cw, ch)]
    else:
        sx, sy, sw, sh = detect_content_rect(small)
        cx, cy, cw, ch = [int(round(v / k_small)) for v in (sx, sy, sw, sh)]
    small = [f[sy:sy + sh, sx:sx + sw] for f in small]
    print(f"  {len(small)} frames, video area {cw}x{ch} at ({cx},{cy}) of {full_shape[1]}x{full_shape[0]}")

    pose = YOLO(os.path.join(args.weights_dir, args.pose_model))
    dets = detect_people(pose, small, args.device)
    at = None
    if args.at:
        at = (args.at[0] * full_shape[1] * k_small - sx, args.at[1] * full_shape[0] * k_small - sy)
    boxes, kps, found, picks = track_pitcher(dets, small[0].shape, at)
    if (~found).sum():
        print(f"  pitcher not found in {(~found).sum()} of {len(found)} frames (those are skipped)")

    cams, weak = camera_path(small, boxes)
    if weak:
        print(f"  camera tracking unsure at {len(weak)} frames "
              f"(t={', '.join(f'{times[i]:.2f}' for i in weak[:6])}{'...' if len(weak) > 6 else ''}s): "
              "a cut or a very fast pan; offsets near there may need a nudge")

    wk = world_keypoints(kps, cams)
    ref_h = float(boxes[0][3] - boxes[0][1]) * float(np.linalg.norm(cams[0][:2, 0]))
    motion = body_motion(wk, ref_h)
    motion[~found] = 0

    wk_raw = world_keypoints(kps, cams, smooth=False)
    wk_raw[~found, :, 2] = 0
    if args.release is not None:
        release = int(np.argmin(np.abs(times - args.release)))
        _, lift = detect_release(wk_raw, times, args.throws, ref_h)
    else:
        release, lift = detect_release(wk_raw, times, args.throws, ref_h)
    print(f"  leg lift peaks at {times[lift]:.3f}s, release at {times[release]:.3f}s"
          f"{' (detected; pass --release to override)' if args.release is None else ''}")

    yaw = estimate_yaw(wk, lift, release, ref_h)
    if yaw > 40:
        print(f"  WARNING: the camera looks about {yaw:.0f} deg off the line to home plate "
              "(0 = behind the plate, 90 = side view). The game shows pitchers from behind "
              "the plate, so these sprites will look turned; find a clip from behind the plate.")
    else:
        print(f"  camera roughly {yaw:.0f} deg off the line to home plate (0 = behind the plate)")

    if str(args.frames).lower() == "all":
        # The set position, then every frame from just before he starts to
        # move, so the motion plays exactly as filmed. With video timing,
        # every frame inside the windup (the first stir of his hands can be
        # too small to register as motion).
        cum = np.cumsum(motion)
        onset = int(np.searchsorted(cum, 0.01 * cum[-1]))
        first = 1 if args.timing == "video" else max(1, onset - 1)
        keys = [0] + list(range(first, len(times)))
    else:
        try:
            n_frames = int(args.frames)
        except ValueError:
            sys.exit(f"--frames {args.frames!r}: a number, or 'all'")
        keys = pick_keyframes(n_frames, motion, times, lift, release, args.spacing)
    if args.timing == "video":
        # Frames that would come up before the pitch starts (the clip runs
        # further back than the windup) are dropped; sprite 1 covers them.
        keys = [keys[0]] + [k for k in keys[1:]
                            if args.windup_ms + (times[k] - times[release]) * 1000.0 / args.slowmo > 0]
    release_k = keys.index(release)
    print(f"  {len(keys)} sprites, release is sprite {release_k + 1}")

    def parse_points(items, flag):
        out = {}
        for item in items:
            try:
                n, xy = item.split(":")
                x, y = (float(v) for v in xy.split(","))
                n = int(n)
            except ValueError:
                sys.exit(f"{flag} {item!r}: expected SPRITE:X,Y, like 12:0.60,0.33")
            if not 1 <= n <= len(keys):
                sys.exit(f"{flag} {item!r}: there are sprites 1 to {len(keys)}")
            # fractions of the whole video frame -> pixels of the cropped frame
            out.setdefault(n, []).append((x * full_shape[1] - cx, y * full_shape[0] - cy))
        return out
    add_points = parse_points(args.add_point, "--add-point")
    strips = []
    for item in args.cut_strip:
        try:
            x0f, y0f, x1f, y1f = (float(v) for v in item.split(","))
        except ValueError:
            sys.exit(f"--cut-strip {item!r}: expected X0,Y0,X1,Y1, like 0.38,0.35,0.44,0.37")
        strips.append((min(x0f, x1f), min(y0f, y1f), max(x0f, x1f), max(y0f, y1f)))
    remove_points = parse_points(args.remove_point, "--remove-point")

    ball = track_ball(small, kps, boxes, release, args.throws) if args.erase_ball else {}
    if ball:
        print(f"  ball followed for {len(ball)} frames after release (erased from the sprites)")

    bg = None
    if args.bg_trim:
        bg = background_model(small, cams, boxes)
        if np.isnan(bg).all():
            bg = None

    print(f"segmenting {len(keys)} keyframes")
    seg = Segmenter(os.path.join(args.weights_dir, args.sam_model), args.device)
    full = read_full_frames(args.video, [src_idx[i] for i in keys])
    # Tracking ran on the downscaled crop; map its coordinates to the
    # full-resolution crop (d is the sub-pixel mismatch between the crops).
    d = np.array([[1, 0, sx / k_small - cx], [0, 1, sy / k_small - cy], [0, 0, 1]], np.float64)
    to_full = d @ np.diag([1 / k_small, 1 / k_small, 1.0])
    to_small = np.linalg.inv(to_full)
    sprites, origins, dbg_frames, dbg_masks, dbg_boxes, dbg_kps = [], [], [], [], [], []
    scale = None
    for n, i in enumerate(keys):
        frame = full[src_idx[i]][cy:cy + ch, cx:cx + cw]
        box = apply(to_full, boxes[i].reshape(2, 2)).ravel()
        kp = kps[i].copy()
        kp[:, :2] = apply(to_full, kp[:, :2])
        if args.denet:
            frame = remove_net(frame, box, args.denet)
        # His standing height in this frame's pixels (the camera may have zoomed).
        body_h = ref_h / k_small / float(np.linalg.norm(cams[i][:2, 0]))
        others = []
        for j, (ob, okp) in enumerate(zip(*dets[i])):
            if j != picks[i]:
                o = okp.copy()
                o[:, :2] = apply(to_full, o[:, :2])
                others.append((apply(to_full, ob.reshape(2, 2)).ravel(), o))
        match = None
        if bg is not None:
            match = background_match(small[i], cams[i], bg, to_small, (frame.shape[1], frame.shape[0]))
        mask = segment(seg, frame, box, kp, others, body_h, match,
                       add_points.get(n + 1, ()), remove_points.get(n + 1, ()),
                       glove_wrist=L_WRIST if args.throws == "R" else R_WRIST, cut_grass=args.cut_grass)
        if not mask.any():
            sys.exit(f"empty mask at t={times[i]:.3f}s")
        cam_full = to_full @ cams[i] @ to_small
        if scale is None:
            ys, _ = np.nonzero(mask)
            scale = args.height / (ys.max() - ys.min() + 1) / float(np.linalg.norm(cam_full[:2, 0]))
        for x0f, y0f, x1f, y1f in strips:
            corners = np.array([[x0f * full_shape[1] - cx, y0f * full_shape[0] - cy],
                                [x1f * full_shape[1] - cx, y1f * full_shape[0] - cy]], np.float64)
            fc = apply(np.linalg.inv(to_full @ cams[i] @ to_small) @ (to_full @ cams[0] @ to_small), corners)
            mask = cut_strip(frame, mask, (*fc.min(0), *fc.max(0)), body_h)
        if n > release_k and i in ball:
            bx, by, br = ball[i]
            frame, mask = erase_ball(frame, mask, apply(to_full, [[bx, by]])[0], br / k_small)
        sprite, origin = cutout_to_game(frame, mask, cam_full, scale, body_h, args.despill)
        sprites.append(sprite)
        origins.append(origin)
        if n == release_k:
            wrist, shoulder = (R_WRIST, R_SHOULDER) if args.throws == "R" else (L_WRIST, L_SHOULDER)
            w_g = apply(cam_full, [kp[wrist, :2]])[0] * scale - origin
            s_g = apply(cam_full, [kp[shoulder, :2]])[0] * scale - origin
            release_world = np.array(hand_tip(sprite, w_g, s_g, args.height)) + origin
        if args.debug:
            dbg_frames.append(frame)
            dbg_masks.append(mask)
            dbg_boxes.append(box)
            dbg_kps.append(kp)
        print(f"  {n + 1}/{len(keys)} t={times[i]:.3f}s {sprite.shape[1]}x{sprite.shape[0]}", flush=True)

    straighten = args.straighten == "on" or (args.straighten == "auto" and yaw > 15)
    shifts = np.zeros(len(keys))
    if straighten:
        # Seen from off to one side, the stride toward the plate reads as a
        # sideways slide across the screen. From behind the plate the hips
        # barely move sideways, so hold their centre where it starts.
        cam_fulls = [to_full @ cams[i] @ to_small for i in keys]
        hip_x = []
        for c, i in zip(cam_fulls, keys):
            kp = kps[i].copy()
            kp[:, :2] = apply(to_full, kp[:, :2])
            hips = kp[[L_HIP, R_HIP]]
            hip_x.append(apply(c, hips[:, :2])[:, 0].mean() * scale if (hips[:, 2] > 0.3).all() else np.nan)
        hip_x = np.array(hip_x)
        good = ~np.isnan(hip_x)
        hip_x = np.interp(np.arange(len(keys)), np.flatnonzero(good), hip_x[good])
        shifts = -(hip_x - hip_x[0])
        if len(shifts) > 20:
            # Frame to frame, the hip joints jitter by a pixel or two; with
            # every frame shown that would read as the sprite shaking.
            pad = np.pad(shifts, 2, mode="edge")
            shifts = np.convolve(pad, np.ones(5) / 5, mode="valid")
            shifts[0] = 0.0
        print(f"  straightened: removed up to {np.abs(shifts).max():.0f} px of sideways slide")
    ox, oy = origins[0]
    offsets = [(int(round(x + sh - ox)), int(round(y - oy))) for (x, y), sh in zip(origins, shifts)]
    release_xy = (int(round(release_world[0] + shifts[release_k] - ox)), int(round(release_world[1] - oy)))
    if args.timing == "video":
        starts = video_timeline(times[keys], release_k, args.windup_ms, args.slowmo)
    else:
        starts = timeline(len(keys), release_k, args.windup_ms, args.hold_ms, args.release_ms, args.follow_ms)
    rows = []
    for n in range(len(keys)):
        until = starts[n + 1] if n + 1 < len(keys) else None
        rows.append((until, n + 1, offsets[n][0], offsets[n][1]))

    for n, s in enumerate(sprites):
        Image.fromarray(s, "RGBA").save(os.path.join(args.out, f"{n + 1}.png"))
    source = f"{os.path.basename(args.video)} ({args.start:g}-{args.end if args.end is not None else 'end'}s)"
    write_snippet(os.path.join(args.out, "draw_pitcher.txt"), source, args.throws, args.windup_ms, len(keys), rows,
                  release_xy, (sprites[0].shape[1], sprites[0].shape[0]), name, yaw)
    write_sheet(os.path.join(args.out, "sheet.png"), sprites, rows, release_k)
    write_preview(os.path.join(args.out, "preview.gif"), sprites, rows, release_xy, args.windup_ms)
    if args.debug:
        write_debug(os.path.join(args.out, "debug.png"), dbg_frames, dbg_boxes, dbg_kps, dbg_masks)
    meta = {
        "video": args.video, "start": args.start, "end": args.end, "throws": args.throws,
        "crop": [cx, cy, cw, ch], "height": args.height, "windup_ms": args.windup_ms,
        "timing": args.timing, "slowmo": args.slowmo,
        "hold_ms": args.hold_ms, "release_ms": args.release_ms, "follow_ms": args.follow_ms,
        "camera_yaw_deg": round(yaw, 1), "straightened": bool(straighten),
        "release_sprite": release_k + 1, "release_point_from_sprite1": release_xy,
        "frames": [{"sprite": n + 1, "video_time": round(float(times[i]), 3), "start_ms": starts[n],
                    "until_ms": rows[n][0], "offset": offsets[n],
                    "size": [int(sprites[n].shape[1]), int(sprites[n].shape[0])]}
                   for n, i in enumerate(keys)],
        "camera_unsure_at": [round(float(times[i]), 3) for i in weak],
        "add_points": args.add_point, "remove_points": args.remove_point, "cut_strips": args.cut_strip,
        "cut_grass": args.cut_grass, "despill": args.despill, "denet": args.denet,
    }
    with open(os.path.join(args.out, "sprites.json"), "w") as f:
        json.dump(meta, f, indent=2)
    print(f"wrote {len(keys)} sprites, draw_pitcher.txt, sheet.png, preview.gif to {args.out}")


if __name__ == "__main__":
    main()
