"""Cut a batter's take and swings out of video into the game's swing bank.

Two steps. First cut every clip on its own (each is one swing, or the take
that every pitch starts with):

    uv run --with ultralytics python -m tools.make_batter_sprites cut CLIP \\
        --kind swing --contact 126 --out sprite_builds/trout/belt_a
    uv run --with ultralytics python -m tools.make_batter_sprites cut TAKE_CLIP \\
        --kind take --out sprite_builds/trout/take

then put the cuts together into the bank the game loads:

    uv run python -m tools.make_batter_sprites bank \\
        --take sprite_builds/trout/take \\
        --swing sprite_builds/trout/belt_a --swing sprite_builds/trout/knee ... \\
        --graft chest=belt_b --out strikefactor/assets/images/batter/trout

Why a bank. A swing cut from one clip always swings at the place that clip's
pitch was, wherever the player aims. A real hitter reaches a low pitch by
bending his knees and tipping his spine and bat down, and a high one by
staying tall and flattening the bat, and the clips show it: each swing at a
different height is a different pose. So every clip is cut whole and the
game, at the moment the player swings, plays the one whose barrel meets the
ball closest to where the bat is going (`strikefactor/gameplay/batter.py`).
Every clip starts from the same stance, leg kick and load, so the take plays
until the swing starts and the chosen swing takes over from its launch.

What `cut` does, on top of `make_pitcher_sprites` (whose tracking, camera
following, SAM 2 cut-out and edge clean-up it reuses):

1. Finds the batter (the tallest person in the first frame) and his joints
   in every frame, and follows the camera.
2. Finds the bat. SAM, prompted with his body, leaves the bat out: it is a
   separate object, and asked about a point on it, SAM as often returns the
   wall behind. The scene behind him doesn't move, so its median over the
   clip, with him masked out, is an empty background; the bat is the long
   thin strip of changed pixels running out from his hands without a break.
   Its pixels are the changed ones in a strip along that line. Frames where
   the bat is hidden behind him get none.
3. Takes the pitched ball out where it is next to him (the game draws its
   own).
4. Scales every sprite so the batter in his stance (frame 1: helmet to the
   bottom of his feet, bat left out) is --height px, and stores every
   sprite's offset from his feet in that first frame. The game stands that
   point on the ground beside the plate, so his size and where the zone
   falls on him come from real feet, not from where a sprite was pasted.
5. For a swing, records the contact frame (--contact, the source frame
   number where the bat meets the ball) and where the bat is in it, and the
   launch: the last frame before the hands move. For the take, the top of
   the leg kick and the frame the front foot comes down.

`bank` lays the cuts on one clock (the take on its front foot coming down,
each swing on its contact frame), finds where each swing's sweet spot is at
contact, joins a swing whose clip cuts away after contact (a home run
camera) to another swing's follow-through, splits each contact sprite into
him and the bat (which the game turns about his hands to put the barrel on
the ball), and writes the sprites and batter.json, plus sheet.png and a
preview GIF per swing to check by eye (--previews: somewhere else than the
game's assets).

The Trout bank was cut from screen recordings of "MLB 13 The Show" batting
practice with --crop 103 226 2813 1583 (the video inside the recording);
the commands are in each cut's cut.json.

Look at debug.png (with --debug) for each cut: the bat line found in every
frame is drawn on it. Where it is wrong, --no-bat N drops it from sprite N
and --bat N:X0,Y0,X1,Y1 sets it by hand (hands, then barrel tip, as fractions
of the video frame). --add-point / --remove-point work as in the pitcher
tool.
"""

import argparse
import json
import math
import os
import shlex
import sys
import warnings

import cv2
import numpy as np

from tools import make_pitcher_sprites as mp

L_SHOULDER, R_SHOULDER = mp.L_SHOULDER, mp.R_SHOULDER
L_WRIST, R_WRIST = mp.L_WRIST, mp.R_WRIST
L_HIP, R_HIP = mp.L_HIP, mp.R_HIP
L_ANKLE, R_ANKLE = mp.L_ANKLE, mp.R_ANKLE
L_KNEE, R_KNEE = 13, 14

# The batter in his stance, helmet to the bottom of his feet, in game px. The
# game's camera is 75 px per foot at the plate (UmpireCamera.scale_y / 30 ft)
# and the batter stands about 0.7 ft nearer it than the plate's front edge,
# so 76.8 px per foot on him; 430 px is 5.6 ft. That is Trout (6'2") in his
# crouch, and it is the height at which The Show's zone box, drawn on its
# own footage, sits on him where MLB's ABS zone for a 6'2" batter (1.67 to
# 3.30 ft) would.
STANCE_HEIGHT_PX = 430

# Hands to barrel tip is about 32 in of a 34 in bat; the sweet spot is about
# 6 in in from the tip.
SWEET_SPOT_FRACTION = 0.8

# The contact sprite is also stored in two layers, him and the bat, so the
# game can turn the bat about his hands and lengthen or shorten it on screen
# to put the barrel on the ball (`gameplay/batter.py`). The bat layer is
# stored lying flat, pointing right, with his hands at BAT_PIVOT_PAD px from
# its left edge.
BAT_PIVOT_PAD = 12


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Cut a batter's take and swings out of video into game sprites.")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("cut", help="cut one clip (a swing or the take) into sprites",
                       formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    c.add_argument("video")
    c.add_argument("--out", required=True)
    c.add_argument("--kind", choices=["swing", "take"], required=True)
    c.add_argument("--start", type=float, default=0.0,
                   help="clip start, seconds: anywhere while he is still in his stance")
    c.add_argument("--end", type=float, default=None,
                   help="clip end, seconds: the finish of the swing, or the end of the take")
    c.add_argument("--contact", type=int, default=None,
                   help="swing: source frame number (counting from 0) where the bat meets the ball")
    c.add_argument("--launch", type=int, default=None,
                   help="swing: source frame number of the last frame before the hands move (default: detected)")
    c.add_argument("--lead-frames", type=int, default=4,
                   help="swing: sprites kept before the launch, for the switch from the take")
    c.add_argument("--crop", type=int, nargs=4, metavar=("X", "Y", "W", "H"), default=None,
                   help="the video inside a screen recording (source px), instead of detecting it; "
                        "detection can stop at a dark band across the picture (a stadium's upper deck)")
    c.add_argument("--height", type=int, default=STANCE_HEIGHT_PX,
                   help="height of the stance (helmet to feet, no bat) in game px")
    c.add_argument("--no-bat", action="append", default=[], type=int, metavar="N",
                   help="sprite N: don't look for the bat (found in the wrong place)")
    c.add_argument("--bat", action="append", default=[], metavar="N:X0,Y0,X1,Y1",
                   help="sprite N: the bat by hand, hands then barrel tip, as fractions of the video frame")
    c.add_argument("--add-point", action="append", default=[], metavar="N:X,Y")
    c.add_argument("--remove-point", action="append", default=[], metavar="N:X,Y")
    c.add_argument("--analysis-width", type=int, default=960)
    c.add_argument("--pose-model", default="yolo11m-pose.pt")
    c.add_argument("--sam-model", default="sam2.1_l.pt")
    c.add_argument("--device", default=None)
    c.add_argument("--weights-dir", default=os.path.join(os.path.expanduser("~"), ".cache", "strikefactor-sprites"))
    c.add_argument("--debug", action="store_true", help="also write debug.png: every frame with its mask and bat")

    b = sub.add_parser("bank", help="put the cuts together into the game's swing bank",
                       formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    b.add_argument("--take", required=True, help="the take's cut directory")
    b.add_argument("--swing", action="append", required=True, metavar="DIR",
                   help="a swing's cut directory; its name is the directory's name")
    b.add_argument("--graft", action="append", default=[], metavar="NAME=DONOR",
                   help="swing NAME's clip cuts away after contact: finish it with DONOR's follow-through")
    b.add_argument("--out", required=True, help="where the game loads the bank from")
    b.add_argument("--previews", default=None, help="where to write sheet.png and the GIFs (default: --out)")
    return p.parse_args(argv)


# ------------------------------------------------------------------ the bat

def hands_point(kp, prev=None):
    """Between his wrists, where the bat is held."""
    w = kp[[L_WRIST, R_WRIST]]
    ok = w[:, 2] > 0.2
    if ok.any():
        return w[ok, :2].mean(0)
    return prev if prev is not None else w[:, :2].mean(0)


def bat_background(small, kps, body_h):
    """The empty scene (analysis px), the per-pixel median of every frame
    with the batter's body masked out. NaN where he always is. The bat
    sweeps through any one pixel for a frame or two, so the median drops it
    too. The camera behind the batter doesn't move, so no warping."""
    h, w = small[0].shape[:2]
    pick = np.linspace(0, len(small) - 1, min(60, len(small))).round().astype(int)
    stack = np.full((len(pick), h, w, 3), np.nan, np.float32)
    for n, i in enumerate(pick):
        reg = cv2.dilate(mp.body_region(kps[i], (h, w), body_h, scale=1.3), mp.disk(mp.odd(0.04 * body_h)))
        f = small[i].astype(np.float32)
        f[reg > 0] = np.nan
        stack[n] = f
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        bg = np.nanmedian(stack, axis=0)
    bg[np.isfinite(stack[..., 0]).sum(0) < 3] = np.nan
    return bg


def find_bat(frame_small, bg, kp, body_h, hands):
    """The bat in one frame (analysis px): (hands, tip, width) or None.

    The candidates are pixels that differ from the empty background and are
    not his body. The bat is the direction out from his hands with the most
    of them in a thin strip; its tip is where they run out."""
    h, w = frame_small.shape[:2]
    d = np.abs(frame_small.astype(np.float32) - bg).max(axis=2)
    fg = np.nan_to_num(d, nan=0.0) > 28
    body = mp.body_region(kp, (h, w), body_h, scale=0.9) > 0
    cand = (fg & ~body).astype(np.uint8)
    cand = cv2.morphologyEx(cand, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    ys, xs = np.nonzero(cand)
    dx, dy = xs - hands[0], ys - hands[1]
    r = np.hypot(dx, dy)
    sel = (r > 0.03 * body_h) & (r < 0.62 * body_h)
    if sel.sum() < 0.05 * body_h:
        return None
    ang = np.degrees(np.arctan2(dy[sel], dx[sel]))
    rr = r[sel]
    half = 0.022 * body_h
    step = 0.02 * body_h

    def strip(a):
        da = (ang - a + 180) % 360 - 180
        return da, (np.abs(da) < 45) & (np.abs(np.radians(da)) * rr < half)

    def run(on):
        """A bat runs out from his hands without a break; pixels that happen
        to line up (the pitcher, a sign, the ball, the edge of his own leg)
        are scattered along the line or start well clear of his hands. Walk
        out in steps of 2% of his height from the first step with any (with
        his arms up round his helmet the bat can be hidden for a third of
        his height out from his hands) and stop at three empty steps in a
        row. What shows must still be a good length of bat. Returns the
        (start, end) distances of the run, or None."""
        steps = np.zeros(32, bool)
        steps[np.minimum((rr[on] / step).astype(int), 31)] = True
        first = next((j for j in range(2, 19) if steps[j]), None)
        if first is None:
            return None
        last, gap = first, 0
        for j in range(first, 32):
            if steps[j]:
                last, gap = j, 0
            else:
                gap += 1
                if gap > 2:
                    break
        if (last + 1) * step < 0.2 * body_h or last - first < 6 or steps[first:last + 1].mean() < 0.75:
            return None
        return first * step, (last + 1) * step

    best = None
    for a in range(0, 360, 2):
        da, on = strip(a)
        span = run(on)
        if span is None:
            continue
        n = int((on & (rr >= span[0]) & (rr <= span[1])).sum())
        if best is None or n > best[0]:
            best = (n, a)
    if best is None:
        return None
    # Refine the angle on the strip's own pixels.
    da, on = strip(best[1])
    a = best[1] + float(np.median(da[on]))
    da, on = strip(a)
    span = run(on)
    if span is None:
        return None
    # Hands to barrel tip is about half his height (body_h is his stance).
    inside = on & (rr <= span[1])
    reach = min(span[1], np.percentile(rr[inside], 98), 0.52 * body_h)
    width = float(np.clip(2.2 * np.median(np.abs(np.radians(da[on])) * rr[on]), 0.012 * body_h, 0.05 * body_h))
    u = np.array([math.cos(math.radians(a)), math.sin(math.radians(a))])
    return np.asarray(hands, float), np.asarray(hands, float) + u * reach, width


def bat_mask(frame, bg_full, hands, tip, width, body_h, body):
    """The bat's pixels (uint8 0/1, frame-sized): inside a strip along the
    bat line, those that differ from the empty background, or where the
    background is never seen (he is always in front of it), and the middle
    of the strip out to the last of them. SAM, asked about a point on a thin
    bat, as often returns the wall behind it; the strip can't take in more
    than the bat. Bits that don't touch him or the bat's main piece (a crowd
    pixel that changed) go."""
    u = (tip - hands) / max(np.hypot(*(tip - hands)), 1e-6)
    a = hands - u * 0.03 * body_h  # the knob sticks out past his hands
    b = tip + u * 0.01 * body_h
    band = np.zeros(frame.shape[:2], np.uint8)
    cv2.line(band, (int(a[0]), int(a[1])), (int(b[0]), int(b[1])), 1, max(3, int(round(1.4 * width))))
    known = bg_full[..., 0] >= 0
    diff = np.abs(frame.astype(np.float32) - bg_full).max(axis=2)
    diff = cv2.GaussianBlur(diff, (0, 0), 1.0)
    # Not the grass, the green wall or the sky: a fast bat is smeared with
    # what is behind it, and those edge pixels change enough to pass. Nor the score
    # bar along the top of the picture, where a bat swung high runs into it.
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    sky = ((hsv[..., 0] >= 90) & (hsv[..., 0] <= 135) & (hsv[..., 1] > 12) & (hsv[..., 2] > 140)).astype(np.uint8)
    m = band & (((diff > 22) & known) | ~known).astype(np.uint8) & (1 - mp.grass_pixels(frame)) & (1 - sky)
    m[:int(0.075 * m.shape[0])] = 0
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, mp.disk(mp.odd(0.6 * width)))
    # A bat has no gaps. Its light handle against the sky, or a stretch of it
    # smeared across a wall, can differ too little from what is behind to
    # pass; on the game's black the barrel then floats free of his hands. So
    # the middle of the strip is his bat all the way out to the furthest
    # changed pixel.
    ys, xs = np.nonzero(m)
    if len(ys):
        along = (xs - a[0]) * u[0] + (ys - a[1]) * u[1]
        end = a + u * np.percentile(along, 98)
        core = np.zeros_like(m)
        cv2.line(core, (int(a[0]), int(a[1])), (int(end[0]), int(end[1])), 1, max(3, int(round(0.8 * width))))
        core[:int(0.075 * m.shape[0])] = 0
        m |= core
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    if n > 2:
        big = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
        near = cv2.dilate(body, mp.disk(mp.odd(0.02 * body_h)))
        for j in range(1, n):
            if j != big and not near[lab == j].any():
                m[lab == j] = 0
    return m


def ball_blobs(small, i, hands, body_h):
    """The pitched ball near his hands (analysis px): [(x, y, r)]."""
    if i < 1 or i + 1 >= len(small):
        return []
    area = math.pi * (0.02 * body_h) ** 2
    out = []
    for x, y, a in mp.ball_candidates(small, i):
        if 0.25 * area <= a <= 3 * area and np.hypot(x - hands[0], y - hands[1]) < 0.75 * body_h:
            out.append((x, y, math.sqrt(a / math.pi)))
    return out


# ------------------------------------------------------------------ events

def detect_launch(wk, contact, body_h):
    """The last frame before the swing, counting back from contact: the
    first frame whose hands had barely moved since the one before."""
    for i in range(contact - 1, 0, -1):
        a, b = hands_point(wk[i - 1]), hands_point(wk[i])
        if np.hypot(*(b - a)) < 0.012 * body_h:
            return i
    return max(0, contact - 3)


def detect_leg_kick(wk, body_h, front_ankle):
    """(top of the leg kick, front foot down) frame numbers: the front
    ankle's highest point, and the first frame after it back within 2% of
    his height of where it stood."""
    y = wk[:, front_ankle, 1].copy()
    ok = wk[:, front_ankle, 2] > 0.3
    if ok.sum() < 3:
        sys.exit("can't follow his front foot")
    y[~ok] = np.interp(np.flatnonzero(~ok), np.flatnonzero(ok), y[ok])
    stand = np.median(y[:max(3, len(y) // 8)])
    top = int(np.argmin(y))
    down = next((i for i in range(top, len(y)) if y[i] > stand - 0.02 * body_h), len(y) - 1)
    return top, down


# ------------------------------------------------------------------ cut

def parse_points(items, flag, n_max, full_shape, cx, cy, size=2):
    out = {}
    for item in items:
        try:
            n, xy = item.split(":")
            vals = [float(v) for v in xy.split(",")]
            n = int(n)
            assert len(vals) == size
        except (ValueError, AssertionError):
            sys.exit(f"{flag} {item!r}: expected N:" + ",".join("X,Y" for _ in range(size // 2)))
        if not 1 <= n <= n_max:
            sys.exit(f"{flag} {item!r}: there are sprites 1 to {n_max}")
        pts = [(vals[k] * full_shape[1] - cx, vals[k + 1] * full_shape[0] - cy) for k in range(0, size, 2)]
        out.setdefault(n, []).append(pts if size > 2 else pts[0])
    return out


def cut(args):
    from PIL import Image
    try:
        from ultralytics import YOLO
    except ImportError:
        sys.exit("needs ultralytics: uv run --with ultralytics python -m tools.make_batter_sprites ...")
    if args.kind == "swing" and args.contact is None:
        sys.exit("a swing needs --contact: the source frame where the bat meets the ball")
    os.makedirs(args.out, exist_ok=True)

    print(f"reading {args.video} {args.start:g}-{args.end if args.end is not None else 'end'}s")
    times, src_idx, small, full_shape = mp.read_clip(args.video, args.start, args.end, args.analysis_width)
    k_small = args.analysis_width / full_shape[1]
    if args.crop:
        cx, cy, cw, ch = args.crop
        sx, sy, sw, sh = [int(round(v * k_small)) for v in (cx, cy, cw, ch)]
    else:
        sx, sy, sw, sh = mp.detect_content_rect(small)
        cx, cy, cw, ch = [int(round(v / k_small)) for v in (sx, sy, sw, sh)]
    small = [f[sy:sy + sh, sx:sx + sw] for f in small]
    print(f"  {len(small)} distinct frames, video area {cw}x{ch} at ({cx},{cy})")

    pose = YOLO(os.path.join(args.weights_dir, args.pose_model))
    dets = mp.detect_people(pose, small, args.device)
    boxes, kps, found, picks = mp.track_pitcher(dets, small[0].shape)
    cams, weak = mp.camera_path(small, boxes)
    if weak:
        print(f"  camera tracking unsure at {len(weak)} frames: a cut? (t={times[weak[0]]:.2f}s ...)")
    wk = mp.world_keypoints(kps, cams, smooth=False)
    ref_h = float(boxes[0][3] - boxes[0][1]) * float(np.linalg.norm(cams[0][:2, 0]))

    def nearest(src):
        return int(np.argmin(np.abs(np.array(src_idx) - src)))

    events = {}
    if args.kind == "swing":
        contact = nearest(args.contact)
        launch = nearest(args.launch) if args.launch is not None else detect_launch(wk, contact, ref_h)
        first = max(1, launch - args.lead_frames)
        events = {"contact": contact, "launch": launch}
        print(f"  launch at {times[launch]:.3f}s (frame {src_idx[launch]}), "
              f"contact at {times[contact]:.3f}s (frame {src_idx[contact]})")
    else:
        top, down = detect_leg_kick(wk, ref_h, L_ANKLE)
        lift = next((i for i in range(top, 0, -1)
                     if wk[i, L_ANKLE, 1] > wk[0, L_ANKLE, 1] - 0.01 * ref_h), 1)
        first = max(1, lift - 3)
        events = {"lift": lift, "leg_kick_top": top, "foot_down": down}
        print(f"  leg kick from {times[lift]:.3f}s, top {times[top]:.3f}s, foot down {times[down]:.3f}s")
    keys = [0] + list(range(first, len(small)))
    print(f"  {len(keys)} sprites")

    bg = bat_background(small, kps, ref_h)
    no_bat = set(args.no_bat)
    bat_by_hand = parse_points(args.bat, "--bat", len(keys), full_shape, cx, cy, size=4)
    add_points = parse_points(args.add_point, "--add-point", len(keys), full_shape, cx, cy)
    remove_points = parse_points(args.remove_point, "--remove-point", len(keys), full_shape, cx, cy)

    d = np.array([[1, 0, sx / k_small - cx], [0, 1, sy / k_small - cy], [0, 0, 1]], np.float64)
    to_full = d @ np.diag([1 / k_small, 1 / k_small, 1.0])
    to_small = np.linalg.inv(to_full)

    # The empty background at full resolution, -1 where it is never seen.
    bg_full = cv2.warpAffine(np.nan_to_num(bg, nan=-1.0), to_full[:2], (cw, ch), flags=cv2.INTER_LINEAR,
                             borderMode=cv2.BORDER_CONSTANT, borderValue=(-1, -1, -1))
    bg_full[(bg_full < 0).any(axis=2)] = -1
    seg = mp.Segmenter(os.path.join(args.weights_dir, args.sam_model), args.device)
    full = mp.read_full_frames(args.video, [src_idx[i] for i in keys])
    sprites, origins, bats, debug = [], [], [], []
    scale = anchor = None
    prev_hands = None
    for n, i in enumerate(keys):
        frame = full[src_idx[i]][cy:cy + ch, cx:cx + cw]
        box = mp.apply(to_full, boxes[i].reshape(2, 2)).ravel()
        kp = kps[i].copy()
        kp[:, :2] = mp.apply(to_full, kp[:, :2])
        body_h = ref_h / k_small / float(np.linalg.norm(cams[i][:2, 0]))
        others = []
        for j, (ob, okp) in enumerate(zip(*dets[i])):
            if j != picks[i]:
                o = okp.copy()
                o[:, :2] = mp.apply(to_full, o[:, :2])
                others.append((mp.apply(to_full, ob.reshape(2, 2)).ravel(), o))
        cam_full = to_full @ cams[i] @ to_small

        body = mp.segment(seg, frame, box, kp, others, body_h, None,
                          add_points.get(n + 1, ()), remove_points.get(n + 1, ()))
        if not body.any():
            sys.exit(f"empty mask at t={times[i]:.3f}s")
        if n == 0:
            # His height and where he stands, from his body alone: the bat
            # sticks up above his helmet in the stance.
            ys, xs = np.nonzero(body)
            if not len(ys):
                sys.exit("no batter in the first frame")
            scale = args.height / (ys.max() - ys.min() + 1) / float(np.linalg.norm(cam_full[:2, 0]))
            feet = ys >= ys.max() - 0.04 * (ys.max() - ys.min())
            anchor = mp.apply(cam_full, [[xs[feet].mean(), ys.max() + 1]])[0] * scale

        hs = hands_point(kps[i], prev_hands)
        prev_hands = hs
        bat = None
        if n + 1 in bat_by_hand:
            (h0, h1), = bat_by_hand[n + 1]
            bat = (np.array(h0), np.array(h1), 0.025 * body_h)
        elif n + 1 not in no_bat:
            found_bat = find_bat(small[i], bg, kps[i], ref_h, hs)
            if found_bat is not None:
                h0, h1, wdt = found_bat
                bat = (mp.apply(to_full, [h0])[0], mp.apply(to_full, [h1])[0], wdt / k_small)
        mask = body
        if bat is not None:
            mask = body | bat_mask(frame, bg_full, bat[0], bat[1], bat[2], body_h, body)
        for bx, by, br in ball_blobs(small, i, hs, ref_h):
            frame, mask = mp.erase_ball(frame, mask, mp.apply(to_full, [[bx, by]])[0], br / k_small)
        sprite, origin = mp.cutout_to_game(frame, mask, cam_full, scale, body_h)
        sprites.append(sprite)
        origins.append(origin)
        if bat is not None:
            g = mp.apply(cam_full, [bat[0], bat[1]]) * scale - anchor
            bats.append([[round(float(v), 1) for v in g[0]], [round(float(v), 1) for v in g[1]]])
        else:
            bats.append(None)
        if args.debug:
            debug.append((frame, mask, kp, bat))
        print(f"  {n + 1}/{len(keys)} t={times[i]:.3f}s {sprite.shape[1]}x{sprite.shape[0]}"
              f"{'' if bat is not None else ' (no bat)'}", flush=True)

    offsets = [(int(round(ox - anchor[0])), int(round(oy - anchor[1]))) for ox, oy in origins]
    for n, s in enumerate(sprites):
        Image.fromarray(s, "RGBA").save(os.path.join(args.out, f"{n + 1}.png"))
    sprite_of = {i: n for n, i in enumerate(keys)}
    meta = {
        "command": "python -m tools.make_batter_sprites " + " ".join(shlex.quote(a) for a in sys.argv[1:]),
        "video": args.video, "kind": args.kind, "start": args.start, "end": args.end,
        "crop": [cx, cy, cw, ch], "height": args.height,
        "events": {k: sprite_of.get(v, None) for k, v in events.items()},
        "frames": [{"sprite": n + 1, "source_frame": int(src_idx[i]), "video_time": round(float(times[i]), 4),
                    "offset": offsets[n], "size": [int(sprites[n].shape[1]), int(sprites[n].shape[0])],
                    "bat": bats[n]}
                   for n, i in enumerate(keys)],
        "camera_unsure_at": [round(float(times[i]), 3) for i in weak],
    }
    missing = [k for k, v in meta["events"].items() if v is None]
    if missing:
        sys.exit(f"{', '.join(missing)} fell outside the sprites cut; widen --start/--end")
    with open(os.path.join(args.out, "cut.json"), "w") as f:
        json.dump(meta, f, indent=1)
    write_cut_sheet(os.path.join(args.out, "sheet.png"), sprites, meta)
    if args.debug:
        write_cut_debug(os.path.join(args.out, "debug.png"), debug)
    print(f"wrote {len(sprites)} sprites, cut.json and sheet.png to {args.out}")


def write_cut_sheet(path, sprites, meta):
    """Every sprite on the game's black, at its offset from his feet, the
    bat line found drawn over it and the events marked."""
    from PIL import Image, ImageDraw
    marks = {v: k for k, v in meta["events"].items()}
    frames = meta["frames"]
    x0 = min(f["offset"][0] for f in frames) - 6
    y0 = min(f["offset"][1] for f in frames) - 6
    x1 = max(f["offset"][0] + f["size"][0] for f in frames) + 6
    y1 = max(f["offset"][1] + f["size"][1] for f in frames) + 6
    cw, chh = x1 - x0, y1 - y0
    z = 0.5
    cols = 10
    cell = (int(cw * z), int(chh * z) + 16)
    rows = (len(sprites) + cols - 1) // cols
    sheet = Image.new("RGB", (cell[0] * cols, cell[1] * rows), (0, 0, 0))
    d = ImageDraw.Draw(sheet)
    for n, (s, f) in enumerate(zip(sprites, frames)):
        c = Image.new("RGBA", (cw, chh), (0, 0, 0, 255))
        im = Image.fromarray(s, "RGBA")
        c.alpha_composite(im, (f["offset"][0] - x0, f["offset"][1] - y0))
        if f["bat"]:
            (hx, hy), (tx, ty) = f["bat"]
            ImageDraw.Draw(c).line([(hx - x0, hy - y0), (tx - x0, ty - y0)], fill=(0, 200, 255), width=2)
        c = c.resize(cell[:1] + (cell[1] - 16,))
        gx, gy = (n % cols) * cell[0], (n // cols) * cell[1]
        sheet.paste(c.convert("RGB"), (gx, gy + 16))
        label = f"{n + 1} {f['video_time']:.3f}s"
        if n in marks:
            label += " " + marks[n].upper()
            d.rectangle([gx, gy + 16, gx + cell[0] - 1, gy + cell[1] - 1], outline=(255, 80, 80), width=2)
        d.text((gx + 2, gy + 2), label, fill=(255, 255, 255))
    sheet.save(path)


def write_cut_debug(path, debug):
    from PIL import Image
    tiles = []
    for frame, mask, kp, bat in debug:
        v = frame.copy()
        v[mask == 0] = (0.35 * v[mask == 0]).astype(np.uint8)
        if bat is not None:
            cv2.line(v, tuple(int(c) for c in bat[0]), tuple(int(c) for c in bat[1]), (0, 200, 255), 4)
        ys, xs = np.nonzero(mask)
        if len(ys):
            x0, y0 = max(0, xs.min() - 60), max(0, ys.min() - 60)
            v = v[y0:ys.max() + 60, x0:xs.max() + 60]
        t = cv2.cvtColor(v, cv2.COLOR_BGR2RGB)
        t = cv2.resize(t, (int(t.shape[1] * 300 / t.shape[0]), 300))
        tiles.append(Image.fromarray(t))
    cols = 8
    W = max(sum(t.width for t in tiles[k:k + cols]) for k in range(0, len(tiles), cols))
    sheet = Image.new("RGB", (W, 300 * ((len(tiles) + cols - 1) // cols)))
    for k in range(0, len(tiles), cols):
        x = 0
        for t in tiles[k:k + cols]:
            sheet.paste(t, (x, 300 * (k // cols)))
            x += t.width
    sheet.save(path)


# ------------------------------------------------------------------ bank

def load_cut(path):
    with open(os.path.join(path, "cut.json")) as f:
        meta = json.load(f)
    meta["dir"] = path
    meta["name"] = os.path.basename(os.path.normpath(path))
    return meta


def sweet_spot(bat):
    (hx, hy), (tx, ty) = bat
    return [round(hx + SWEET_SPOT_FRACTION * (tx - hx), 1), round(hy + SWEET_SPOT_FRACTION * (ty - hy), 1)]


def split_bat(img, offset, bat, stance_px):
    """The contact sprite `img` (PIL RGBA, top-left at `offset` from his
    feet) in two layers: him, and the bat (`bat`: hands and tip, from his
    feet) out past his hands, lifted off along the strip it lies in. Returns
    (him, his offset, the bat turned to lie flat pointing right, its length
    from his hands in px, its angle on screen in degrees, clockwise from
    pointing right)."""
    from PIL import Image, ImageDraw
    (hx, hy), (tx, ty) = bat
    pad = int(0.6 * stance_px)
    ox, oy = offset
    canvas = Image.new("RGBA", (img.width + 2 * pad, img.height + 2 * pad), (0, 0, 0, 0))
    canvas.paste(img, (pad, pad))
    h = np.array([hx - ox + pad, hy - oy + pad], float)
    t = np.array([tx - ox + pad, ty - oy + pad], float)
    length = float(np.hypot(*(t - h)))
    u = (t - h) / max(length, 1e-6)
    a, b = h + u * 0.05 * stance_px, t + u * 0.03 * stance_px
    half = max(3, int(0.0225 * stance_px))
    band = Image.new("L", canvas.size, 0)
    ImageDraw.Draw(band).line([tuple(a), tuple(b)], fill=255, width=2 * half + 1)
    band = np.array(band).astype(np.uint16)
    arr = np.array(canvas)
    lifted, rest = arr.copy(), arr.copy()
    lifted[..., 3] = (arr[..., 3] * band // 255).astype(np.uint8)
    rest[..., 3] = (arr[..., 3] * (255 - band) // 255).astype(np.uint8)
    him = Image.fromarray(rest, "RGBA")
    x0, y0, x1, y1 = him.getbbox()
    him = him.crop((x0, y0, x1, y1))
    angle = math.degrees(math.atan2(u[1], u[0]))
    # PIL turns anticlockwise on screen for a positive angle.
    flat = Image.fromarray(lifted, "RGBA").rotate(angle, resample=Image.BICUBIC, center=tuple(h))
    reach = int(math.ceil(length + 0.04 * stance_px))
    flat = flat.crop((int(h[0]) - BAT_PIVOT_PAD, int(h[1]) - half - 2,
                      int(h[0]) + reach, int(h[1]) + half + 3))
    return him, [ox - pad + x0, oy - pad + y0], flat, round(length, 1), round(angle, 2)


def bank(args):
    from PIL import Image
    os.makedirs(args.out, exist_ok=True)
    previews = args.previews or args.out
    os.makedirs(previews, exist_ok=True)
    take = load_cut(args.take)
    if take["kind"] != "take":
        sys.exit(f"{args.take} is a {take['kind']} cut, not the take")
    swings = {m["name"]: m for m in (load_cut(p) for p in args.swing)}
    for m in swings.values():
        if m["kind"] != "swing":
            sys.exit(f"{m['dir']} is a {m['kind']} cut, not a swing")
    grafts = {}
    for g in args.graft:
        name, _, donor = g.partition("=")
        if name not in swings or donor not in swings:
            sys.exit(f"--graft {g}: both must be among the --swing directories ({', '.join(swings)})")
        grafts[name] = donor

    def frame_entry(meta, n, prefix, k, t0):
        f = meta["frames"][n]
        name = f"{prefix}_{k:02d}.png"
        Image.open(os.path.join(meta["dir"], f"{n + 1}.png")).save(os.path.join(args.out, name))
        return {"file": name, "t_ms": int(round((f["video_time"] - t0) * 1000)), "offset": f["offset"]}

    ev = take["events"]
    t0 = take["frames"][ev["foot_down"]]["video_time"]
    take_frames = [frame_entry(take, n, "take", n + 1, t0) for n in range(len(take["frames"]))]
    # Sprite 1 is the stance: held until the leg kick, whenever that is.
    take_frames[0]["t_ms"] = None
    out = {
        "source": "tools/make_batter_sprites.py",
        "stance_height_px": take["height"],
        "take": {"frames": take_frames,
                 "lift_ms": take_frames[ev["lift"]]["t_ms"],
                 "leg_kick_top_ms": take_frames[ev["leg_kick_top"]]["t_ms"],
                 "foot_down_ms": 0},
        "swings": [],
    }
    for name, m in swings.items():
        ev = m["events"]
        contact, launch = ev["contact"], ev["launch"]
        bat = m["frames"][contact]["bat"]
        if bat is None:
            sys.exit(f"{name}: no bat found on the contact frame; set it with --bat")
        tc = m["frames"][contact]["video_time"]
        # From a few frames before the launch (the switch from the take may
        # land there) through the end; frame 1 is the stance and isn't used.
        first = max(1, launch - 2)
        ns = list(range(first, len(m["frames"])))
        frames = []
        for k, n in enumerate(ns):
            frames.append(frame_entry(m, n, name, k + 1, tc))
        if name in grafts:
            donor = swings[grafts[name]]
            dc = donor["events"]["contact"]
            dtc = donor["frames"][dc]["video_time"]
            last_t = frames[-1]["t_ms"]
            for n in range(dc + 1, len(donor["frames"])):
                e = frame_entry(donor, n, name, len(frames) + 1, dtc)
                if e["t_ms"] > last_t:
                    frames.append(e)
        contact_frame = frames[contact - first]
        img = Image.open(os.path.join(args.out, contact_frame["file"])).convert("RGBA")
        him, him_offset, flat, length, angle = split_bat(img, contact_frame["offset"], bat, take["height"])
        him.save(os.path.join(args.out, f"{name}_contact_body.png"))
        flat.save(os.path.join(args.out, f"{name}_contact_bat.png"))
        layers = {"body": {"file": f"{name}_contact_body.png", "offset": him_offset},
                  "bat": {"file": f"{name}_contact_bat.png", "pivot": [BAT_PIVOT_PAD, flat.height // 2],
                          "hands": bat[0], "length": length, "angle_deg": angle}}
        out["swings"].append({
            "name": name,
            "frames": frames,
            "launch_ms": frames[launch - first]["t_ms"],
            "contact_index": contact - first,
            "sweet_spot": sweet_spot(bat),
            "bat_at_contact": bat,
            "contact_layers": layers,
            "graft": grafts.get(name),
        })
    out["swings"].sort(key=lambda s: s["sweet_spot"][1])
    with open(os.path.join(args.out, "batter.json"), "w") as f:
        json.dump(out, f, indent=1)
    write_bank_sheet(os.path.join(previews, "sheet.png"), args.out, out)
    for s in out["swings"]:
        write_swing_gif(os.path.join(previews, f"{s['name']}.gif"), args.out, out, s)
    print(f"bank of {len(out['swings'])} swings written to {args.out}:")
    for s in out["swings"]:
        print(f"  {s['name']:>12}: sweet spot {s['sweet_spot']} px from his feet, "
              f"{len(s['frames'])} sprites, launch {s['launch_ms']} ms before contact"
              f"{', follow-through from ' + s['graft'] if s['graft'] else ''}")


def _canvas_bounds(frames, pad=10):
    x0 = min(f["offset"][0] for f in frames) - pad
    y0 = min(f["offset"][1] for f in frames) - pad
    return x0, y0


def write_bank_sheet(path, folder, bank_meta):
    """Each swing's contact sprite, standing where the game puts him, with
    its sweet spot marked (what the aim chooses between), and the same split
    into him and the bat the game turns to meet the ball."""
    from PIL import Image, ImageDraw
    cells = []
    for s in bank_meta["swings"]:
        f = s["frames"][s["contact_index"]]
        im = Image.open(os.path.join(folder, f["file"])).convert("RGBA")
        c = Image.new("RGBA", (560, 520), (0, 0, 0, 255))
        ax, ay = 200, 500  # his feet
        c.alpha_composite(im, (ax + f["offset"][0], ay + f["offset"][1]))
        d = ImageDraw.Draw(c)
        (hx, hy), (tx, ty) = s["bat_at_contact"]
        d.line([(ax + hx, ay + hy), (ax + tx, ay + ty)], fill=(0, 200, 255), width=1)
        px, py = s["sweet_spot"]
        d.ellipse([ax + px - 5, ay + py - 5, ax + px + 5, ay + py + 5], outline=(255, 220, 0), width=2)
        d.line([(0, ay + py), (560, ay + py)], fill=(255, 220, 0, 120), width=1)
        d.text((6, 6), f"{s['name']}  sweet spot {-py:.0f} px up", fill="white")
        cells.append(c)
        layers = s["contact_layers"]
        c = Image.new("RGBA", (560, 520), (0, 0, 0, 255))
        body = Image.open(os.path.join(folder, layers["body"]["file"])).convert("RGBA")
        c.alpha_composite(body, (ax + layers["body"]["offset"][0], ay + layers["body"]["offset"][1]))
        bat = Image.open(os.path.join(folder, layers["bat"]["file"])).convert("RGBA")
        c.alpha_composite(bat, (20, 470))
        ImageDraw.Draw(c).text((6, 6), f"{s['name']}: him, and the bat laid flat", fill="white")
        cells.append(c)
    per_row = 2
    rows = (len(cells) + per_row - 1) // per_row
    sheet = Image.new("RGBA", (560 * per_row, 520 * rows), (0, 0, 0, 255))
    for k, c in enumerate(cells):
        sheet.alpha_composite(c, (560 * (k % per_row), 520 * (k // per_row)))
    sheet.convert("RGB").save(path)


def write_swing_gif(path, folder, bank_meta, swing):
    """The take into this swing, the switch 100 ms before contact, at game
    speed (20 ms a frame)."""
    from PIL import Image, ImageDraw
    take = bank_meta["take"]["frames"]
    seq = [(f["t_ms"] if f["t_ms"] is not None else -10 ** 9, f) for f in take]
    launch = swing["launch_ms"]
    contact_at = 400  # ms after the foot comes down
    timeline = [(t, f) for t, f in seq if t < contact_at + launch]
    timeline += [(contact_at + f["t_ms"], f) for f in swing["frames"] if f["t_ms"] >= launch]
    start = take[1]["t_ms"] - 100
    end = contact_at + swing["frames"][-1]["t_ms"] + 300
    ims = {}
    W, H, ax, ay = 560, 520, 200, 500
    out = []
    for t in range(start, end, 20):
        cur = None
        for tt, f in timeline:
            if tt <= t:
                cur = f
        cur = cur or take[0]
        if cur["file"] not in ims:
            ims[cur["file"]] = Image.open(os.path.join(folder, cur["file"])).convert("RGBA")
        c = Image.new("RGBA", (W, H), (0, 0, 0, 255))
        c.alpha_composite(ims[cur["file"]], (ax + cur["offset"][0], ay + cur["offset"][1]))
        ImageDraw.Draw(c).text((6, 6), f"{swing['name']}  {t - contact_at:+d} ms", fill="white")
        out.append(c.convert("P", palette=Image.ADAPTIVE))
    out[0].save(path, save_all=True, append_images=out[1:], duration=20, loop=0)


def main(argv=None):
    args = parse_args(argv)
    if args.cmd == "cut":
        cut(args)
    else:
        bank(args)


if __name__ == "__main__":
    main()
