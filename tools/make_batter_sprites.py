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
   thin strip of changed pixels running out from his hands without a break
   (not counting the pitcher after contact: his kicking leg lines up with a
   bat hidden behind the batter). Its pixels are the changed ones in a strip
   along that line. Frames where the bat is hidden behind him get none.
3. Takes the scenery out of the cut. SAM takes in sky, trees and grass seen
   through the gaps between his arms and helmet, chin and forearm, and
   legs. With his body and bat now cut out of every frame, the median of
   what is left is the empty scene behind him (`clean_plate`), and whatever
   of the cut matches it, or is plainly green or sky blue, goes
   (`scenery_pixels`). debug.png shows what went in purple. Where he never
   moves off a patch of the scene in one clip (between his arms and his
   chest in the take), --plate-from the other clips' cuts fills it in.
4. Takes the pitched ball out where it is next to him (the game draws its
   own).
5. Scales every sprite so the batter in his stance (frame 1: helmet to the
   bottom of his feet, bat left out) is --height px, and stores every
   sprite's offset from his feet in that first frame. The game stands that
   point on the ground beside the plate, so his size and where the zone
   falls on him come from real feet, not from where a sprite was pasted.
6. For a swing, records the contact frame (--contact, the source frame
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

Look at debug.png (with --debug) for each cut, or at debug/N.jpg beside
sprite N: the bat line found in every frame is drawn on it, and what was
taken out as scenery is purple. Where the bat is wrong, --no-bat N drops it
from sprite N and --bat N:X0,Y0,X1,Y1 sets it by hand (hands, then barrel
tip, as fractions of the video frame; cut.json gives each found bat that
way as "bat_in_video"). Where SAM lost part of him (his helmet behind the
bat, a hand), --add-point N:X,Y marks it, and --remove-point N:X,Y marks
scenery to drop. Cutting his body out (SAM) is the slow step, so it is kept
in OUT/.sam_cache and a cut run again with other settings redoes only the
frames whose points changed (--fresh redoes them all).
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

# The score bar along the top of the picture (fractions of the video:
# x0, y0, x1, y1). A bat swung high can cross it, and its pitch count
# changes during a clip, so nothing in it is taken as bat. Only the bar
# itself: the bat in his stance runs up to the top of the picture beside it.
HUD_BOX = (0.278, 0.0, 0.735, 0.07)

# How close (max over BGR of the lightly blurred difference) a pixel of the
# cut must be to the empty scene behind him to count as scenery, not him.
# The empty scene of a still camera repeats to within 3 levels for 95% of
# pixels (9 for 99%); he differs from what is behind him by far more.
SCENERY_TOL = 12

# The sky ends at the stadium's roof line, a third of the way down the
# picture (fraction of the video's height).
SKY_BOTTOM = 0.33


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
    c.add_argument("--plate-from", action="append", default=[], metavar="DIR",
                   help="another cut of the same camera (same --crop): where he never moves off the scene "
                        "behind him in this clip, use what that one shows")
    c.add_argument("--fresh", action="store_true",
                   help="cut his body out of every frame again (SAM) instead of using OUT/.sam_cache")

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


def find_bat(frame_small, bg, kp, body_h, hands, exclude=None):
    """The bat in one frame (analysis px): (hands, tip, width) or None.

    The candidates are pixels that differ from the empty background and are
    not his body, nor anyone else (`exclude`: the pitcher, whose kicking leg
    lines up with a hidden bat in the follow-through). The bat
    is the direction out from his hands with the most of them in a thin
    strip; its tip is where they run out."""
    h, w = frame_small.shape[:2]
    d = np.abs(frame_small.astype(np.float32) - bg).max(axis=2)
    fg = np.nan_to_num(d, nan=0.0) > 28
    body = mp.body_region(kp, (h, w), body_h, scale=0.9) > 0
    cand = (fg & ~body).astype(np.uint8)
    if exclude is not None:
        cand &= 1 - exclude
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
    hands = np.asarray(hands, float)
    # The line itself, fitted to the bat's own pixels: the wrists the pose
    # model gives are under his gloves, not on the handle, and a line pinned
    # to them runs beside the bat near his hands (through the gap between
    # the handle and his forearm, where the sky shows).
    run_px = on & (rr >= span[0]) & (rr <= reach)
    if run_px.sum() >= 10:
        pts = np.stack([xs[sel][run_px], ys[sel][run_px]], axis=1).astype(np.float32)
        vx, vy, x0, y0 = cv2.fitLine(pts, cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()
        v = np.array([vx, vy], float)
        if v @ u < 0:
            v = -v
        if v @ u > math.cos(math.radians(12)):
            p0 = np.array([x0, y0], float)
            hands = p0 + v * ((hands - p0) @ v)
            u = v
    return hands, hands + u * reach, width


def hud_box(shape):
    """The score bar (frame-sized uint8 0/1)."""
    h, w = shape[:2]
    m = np.zeros((h, w), np.uint8)
    x0, y0, x1, y1 = HUD_BOX
    m[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)] = 1
    return m


def bat_mask(frame, bg_full, hands, tip, width, body_h, body, exclude=None):
    """The bat's pixels (uint8 0/1, frame-sized): inside a strip along the
    bat line, those that differ from the empty background, or in the middle
    of the strip where the background is never seen (he is always in front
    of it), and the middle of the strip out to the last of them. SAM, asked about a point on a thin
    bat, as often returns the wall behind it; the strip can't take in more
    than the bat. Bits that don't touch him or the bat's main piece (a crowd
    pixel that changed) go, and so does anything in `exclude` (the score
    bar)."""
    u = (tip - hands) / max(np.hypot(*(tip - hands)), 1e-6)
    a = hands - u * 0.03 * body_h  # the knob sticks out past his hands
    b = tip + u * 0.01 * body_h
    band = np.zeros(frame.shape[:2], np.uint8)
    cv2.line(band, (int(a[0]), int(a[1])), (int(b[0]), int(b[1])), 1, max(3, int(round(1.4 * width))))
    known = bg_full[..., 0] >= 0
    diff = np.abs(frame.astype(np.float32) - bg_full).max(axis=2)
    diff = cv2.GaussianBlur(diff, (0, 0), 1.0)
    # Not the grass, the green wall or the sky: a fast bat is smeared with
    # what is behind it, and those edge pixels change enough to pass.
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    sky = ((hsv[..., 0] >= 90) & (hsv[..., 0] <= 135) & (hsv[..., 1] > 12) & (hsv[..., 2] > 140)).astype(np.uint8)
    if exclude is None:
        exclude = np.zeros_like(band)
    # Where the background is never seen, only the middle of the strip: the
    # wall between the handle and his chest, never seen either, is not bat.
    middle = np.zeros_like(band)
    cv2.line(middle, (int(a[0]), int(a[1])), (int(b[0]), int(b[1])), 1, max(3, int(round(0.8 * width))))
    m = band & ((diff > 22) & known).astype(np.uint8) | middle & (~known).astype(np.uint8)
    m &= (1 - mp.grass_pixels(frame)) & (1 - sky)
    m &= 1 - exclude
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
        core &= 1 - exclude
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


def others_mask(dets_i, pick, shape, own_box):
    """Everyone else the pose model found (the pitcher), as the region
    around their joints (uint8 0/1, in the detections' px): not their box,
    which at contact the barrel, pointing at the pitcher, lies across. A
    second detection of the batter himself (a box mostly on his) is left
    out."""
    m = np.zeros(shape[:2], np.uint8)
    for j, (b, kp) in enumerate(zip(*dets_i)):
        if j == pick or mp.iou(b, own_box) > 0.3:
            continue
        m |= (mp.body_region(kp, shape, float(b[3] - b[1])) > 0).astype(np.uint8)
    return m


# ------------------------------------------------------------------ scenery

def unpack(packed, shape):
    """A mask kept np.packbits'd (an 83-frame clip's masks are 1.1 GB
    unpacked) back to uint8 0/1."""
    return np.unpackbits(packed, count=shape[0] * shape[1]).reshape(shape)


def clean_plate(frames, his_mask, hidden_bat, body_h, fallback, max_frames=48):
    """The scene behind him (frame px, float32 BGR, -1 where it is never
    seen, or seen to change): per pixel, the median over the clip of the
    frames where neither he nor his bat is there. `his_mask(n)` is his body and bat in frame n,
    `hidden_bat` the frames whose bat wasn't found (hands, reach) and could
    be anywhere around his hands. The camera doesn't move (sub-pixel over a
    clip), so no warping. Outside where he ever is, `fallback`."""
    n = len(frames)
    pick = sorted(set(np.linspace(0, n - 1, min(max_frames, n)).round().astype(int).tolist()))
    k = mp.disk(mp.odd(0.03 * body_h))
    excl = []
    union = np.zeros(frames[0].shape[:2], np.uint8)
    for j in pick:
        e = cv2.dilate(his_mask(j), k)
        if hidden_bat[j] is not None:
            (hx, hy), r = hidden_bat[j]
            cv2.circle(e, (int(hx), int(hy)), int(r), 1, -1)
        excl.append(e)
        union |= e
    plate = fallback.astype(np.float32).copy()
    ys, xs = np.nonzero(union)
    if not len(ys):
        return plate
    pad = int(0.1 * body_h)
    H, W = union.shape
    x0, x1 = max(0, xs.min() - pad), min(W, xs.max() + pad + 1)
    y0, y1 = max(0, ys.min() - pad), min(H, ys.max() + pad + 1)
    for r0 in range(y0, y1, 64):
        r1 = min(y1, r0 + 64)
        stack = np.stack([frames[j][r0:r1, x0:x1] for j in pick]).astype(np.float32)
        hide = np.stack([e[r0:r1, x0:x1] for e in excl]).astype(bool)
        stack[hide] = np.nan
        # Quartiles of the looks at each pixel (np.sort puts the NaNs last;
        # np.nanpercentile is 50x slower).
        looks = (~hide).sum(0)
        srt = np.sort(stack, axis=0)

        def quantile(q):
            k = np.clip(np.floor(q * (looks - 1)).astype(np.int64), 0, len(pick) - 1)
            return np.take_along_axis(srt, k[None, ..., None].repeat(3, axis=-1), axis=0)[0]

        q1, med, q3 = quantile(0.25), quantile(0.5), quantile(0.75)
        # Too few looks, or looks that disagree (the scene moves there: the
        # crowd, a flag; or a frame whose cut missed part of him left him in):
        # not known.
        med[(looks < 3) | ((q3 - q1).max(axis=2) > 20)] = -1
        plate[r0:r1, x0:x1] = med
    return plate


def green_pixels(frame):
    """Plainly green (grass, trees, the outfield wall), uint8 0/1. Less
    saturated than `make_pitcher_sprites.grass_pixels` takes: the trees
    behind his head in the shade are a dull green. Nothing on him is green,
    and the bounce light off the grass on his white pants is far paler."""
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    return ((hsv[..., 0] >= 33) & (hsv[..., 0] <= 90) & (hsv[..., 1] >= 45) & (hsv[..., 2] >= 40)).astype(np.uint8)


def despill_green(sprite):
    """No colour on him is greener than its red or blue: the half-tone edge
    pixels left between him and the trees or grass (a blend of both) lose
    their green tint and read as shadow on the game's black."""
    rgb = sprite[..., :3]
    rgb[..., 1] = np.minimum(rgb[..., 1], np.maximum(rgb[..., 0], rgb[..., 2]))
    return sprite


def scenery_pixels(frame, plate, body, kp, body_h):
    """What of his cut-out is the scene behind him (uint8 0/1): sky, trees
    or grass SAM took in through a gap (between his arms and his helmet, his
    chin and his forearm, his legs) or along his outline.

    A pixel is scenery where it matches the empty scene behind him to within
    SCENERY_TOL, or is plainly grass or tree green (nothing on him is), or
    plainly sky blue along his outline (above SKY_BOTTOM). Taken as a whole
    piece, and only a piece that is either on his outline or big enough to
    be a gap and not mostly white: a pixel of him that happens to match what
    is behind it is a speck inside him, and his white gloves can match a
    cloud. Below his belt, near-white matches stay: that is his pants over
    the chalk of the batter's box."""
    known = (plate[..., 0] >= 0).astype(np.uint8)
    known = cv2.erode(known, np.ones((5, 5), np.uint8))
    f = cv2.GaussianBlur(frame, (0, 0), 1.0).astype(np.float32)
    pb = cv2.GaussianBlur(np.where(plate >= 0, plate, 0).astype(np.float32), (0, 0), 1.0)
    d = np.abs(f - pb).max(axis=2)
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    hh, ss, vv = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    match = ((d < SCENERY_TOL) & (known > 0)).astype(np.uint8)
    hips = kp[[L_HIP, R_HIP]]
    if (hips[:, 2] > 0.3).any():
        belt = int(hips[hips[:, 2] > 0.3, 1].mean())
        white = (ss < 40) & (vv > 170)
        match[belt:][white[belt:]] = 0
    match |= green_pixels(frame)
    band = body & (1 - cv2.erode(body, mp.disk(mp.odd(0.05 * body_h))))
    sky = ((hh >= 95) & (hh <= 125) & (ss >= 45) & (vv >= 150)).astype(np.uint8)
    # Only up where the sky is: his white pants in shade under a blue sky
    # are as blue.
    sky[int(SKY_BOTTOM * sky.shape[0]):] = 0
    match |= sky & band
    match &= body
    match = cv2.morphologyEx(match, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    outline = body & (1 - cv2.erode(body, np.ones((3, 3), np.uint8)))
    n, lab, st, _ = cv2.connectedComponentsWithStats(match, connectivity=8)
    if n < 2:
        return match
    on_outline = np.zeros(n, bool)
    on_outline[np.unique(lab[outline > 0])] = True
    # A gap he closes all round (sky between his forearm and his shoulder)
    # is scenery once it is more than a speck, unless it is mostly white:
    # his gloves against a cloud.
    whitish = ((ss < 40) & (vv > 170)).astype(np.float32)
    white_share = np.bincount(lab.ravel(), weights=whitish.ravel(), minlength=n) / np.maximum(
        st[:, cv2.CC_STAT_AREA], 1)
    gap = (st[:, cv2.CC_STAT_AREA] >= 0.0002 * body_h * body_h) & (white_share < 0.5)
    keep = on_outline | gap
    keep[0] = False
    return keep[lab].astype(np.uint8)


def tidy(m, body_h):
    """After scenery is taken out: drop specks and slivers left hanging,
    and smooth the outline, without closing the gaps just opened."""
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, mp.disk(mp.odd(0.006 * body_h)))
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    if n > 2:
        big = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
        near = cv2.dilate((lab == big).astype(np.uint8), mp.disk(mp.odd(0.03 * body_h)))
        for j in range(1, n):
            if j != big and not (st[j, cv2.CC_STAT_AREA] > 0.01 * st[big, cv2.CC_STAT_AREA] and near[lab == j].any()):
                m[lab == j] = 0
    smooth = cv2.GaussianBlur(m.astype(np.float32), (0, 0), max(0.8, 0.003 * body_h))
    return (smooth > 0.5).astype(np.uint8)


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
    del pose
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
    full = mp.read_full_frames(args.video, [src_idx[i] for i in keys])
    hud = hud_box((ch, cw))

    # 1. His body in every frame (SAM). Slow, so kept in .sam_cache beside
    # the sprites: a cut run again with other --bat / --no-bat settings
    # reuses it, and a frame is cut again only when its --add-point /
    # --remove-point marks change (or with --fresh).
    cache_dir = os.path.join(args.out, ".sam_cache")
    os.makedirs(cache_dir, exist_ok=True)
    cache_index = os.path.join(cache_dir, "index.json")
    cache = {}
    if os.path.exists(cache_index) and not args.fresh:
        with open(cache_index) as f:
            cache = json.load(f)
    seg = None
    rows = []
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
        adds, rems = add_points.get(n + 1, ()), remove_points.get(n + 1, ())
        key = str(int(src_idx[i]))
        marks = [[list(map(float, p)) for p in adds], [list(map(float, p)) for p in rems],
                 [cx, cy, cw, ch], args.sam_model]
        cached = cache.get(key)
        body = None
        from_cache = False
        if cached is not None and cached["marks"] == marks:
            img = cv2.imread(os.path.join(cache_dir, f"{key}.png"), cv2.IMREAD_GRAYSCALE)
            if img is not None:
                body = np.zeros((ch, cw), np.uint8)
                x, y = cached["at"]
                body[y:y + img.shape[0], x:x + img.shape[1]] = img > 127
                from_cache = True
        if body is None:
            if seg is None:
                seg = mp.Segmenter(os.path.join(args.weights_dir, args.sam_model), args.device)
            body = mp.segment(seg, frame, box, kp, others, body_h, None, adds, rems)
            if not body.any():
                sys.exit(f"empty mask at t={times[i]:.3f}s")
            ys, xs = np.nonzero(body)
            cv2.imwrite(os.path.join(cache_dir, f"{key}.png"),
                        body[ys.min():ys.max() + 1, xs.min():xs.max() + 1] * 255)
            cache[key] = {"at": [int(xs.min()), int(ys.min())], "marks": marks}
            with open(cache_index, "w") as f:
                json.dump(cache, f)
        rows.append(dict(i=i, frame=frame, box=box, kp=kp, body_h=body_h, cam=cam_full, body=np.packbits(body)))
        print(f"  body {n + 1}/{len(keys)} t={times[i]:.3f}s{' (cached)' if from_cache else ''}",
              flush=True)

    # 2. The bat in every frame, against the empty background of the clip
    # made with his body only roughly masked out.
    prev_hands = None
    for n, r in enumerate(rows):
        i = r["i"]
        hs = hands_point(kps[i], prev_hands)
        prev_hands = hs
        r["hands_small"] = hs
        r["balls"] = ball_blobs(small, i, hs, ref_h)
        # Up to contact the bat is in front of the pitcher in the
        # picture (at contact the barrel lies along his kicked-back leg), so
        # he is taken out of the search only after that.
        excl_small = None
        if args.kind == "take" or i > events["contact"]:
            excl_small = others_mask(dets[i], picks[i], small[i].shape, boxes[i])
        bat = None
        if n + 1 in bat_by_hand:
            (h0, h1), = bat_by_hand[n + 1]
            bat = (np.array(h0), np.array(h1), 0.025 * r["body_h"])
        elif n + 1 not in no_bat:
            found_bat = find_bat(small[i], bg, kps[i], ref_h, hs, excl_small)
            if found_bat is not None:
                h0, h1, wdt = found_bat
                bat = (mp.apply(to_full, [h0])[0], mp.apply(to_full, [h1])[0], wdt / k_small)
        r["bat"] = bat
        if bat is not None:
            body = unpack(r["body"], (ch, cw))
            r["bat_mask"] = np.packbits(bat_mask(r["frame"], bg_full, bat[0], bat[1], bat[2], r["body_h"], body, hud))
        else:
            r["bat_mask"] = None

    # 3. The empty scene behind him, now with his body and bat cut out
    # exactly, and from that, the bat again and the scenery SAM took in.
    hidden = []
    for n, r in enumerate(rows):
        if r["bat"] is None and n + 1 not in no_bat:
            hidden.append((mp.apply(to_full, [r["hands_small"]])[0], 0.6 * r["body_h"]))
        else:
            hidden.append(None)
    def his_mask(n):
        m = unpack(rows[n]["body"], (ch, cw))
        if rows[n]["bat_mask"] is not None:
            m |= unpack(rows[n]["bat_mask"], (ch, cw))
        return m

    plate = clean_plate([r["frame"] for r in rows], his_mask, hidden, ref_h / k_small, bg_full)
    for r in rows:
        del r["bat_mask"]
    # Kept for the other clips' cuts (--plate-from), this clip's own.
    known = plate[..., 0] >= 0
    cv2.imwrite(os.path.join(cache_dir, "plate.png"),
                np.dstack([np.clip(plate, 0, 255).astype(np.uint8), known.astype(np.uint8) * 255]))
    # Where he never moves off it in this clip (between his arms and his
    # chest in the stance), another clip of the same camera may show it.
    others = []
    for d in args.plate_from:
        img = cv2.imread(os.path.join(d, ".sam_cache", "plate.png"), cv2.IMREAD_UNCHANGED)
        if img is None or img.shape[:2] != plate.shape[:2]:
            print(f"  no empty scene of the same size in {d}: cut it first (same --crop)")
            continue
        others.append(np.where(img[..., 3:] > 0, img[..., :3].astype(np.float32), np.nan))
    if others:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            fill = np.nanmedian(np.stack(others), axis=0)
        gap = ~known & np.isfinite(fill[..., 0])
        plate[gap] = fill[gap]
        print(f"  {int(gap.sum())} px of the empty scene filled in from {len(others)} other clips")
    print("  empty scene behind him made", flush=True)
    if args.debug:
        pv = np.where(plate >= 0, plate, 0).astype(np.uint8)
        pv[plate[..., 0] < 0] = (255, 0, 255)
        cv2.imwrite(os.path.join(args.out, "plate.jpg"), cv2.resize(pv, None, fx=0.5, fy=0.5))

    sprites, origins, bats, bats_src, debug = [], [], [], [], []
    scale = anchor = None
    for n, r in enumerate(rows):
        i, frame, body_h, bat = r["i"], r["frame"], r["body_h"], r["bat"]
        body = unpack(r["body"], (ch, cw))
        scenery = scenery_pixels(frame, plate, body, r["kp"], body_h)
        body &= 1 - scenery
        body = tidy(body, body_h)
        if not body.any():
            sys.exit(f"nothing left of him at t={times[i]:.3f}s")
        if n == 0:
            # His height and where he stands, from his body alone: the bat
            # sticks up above his helmet in the stance.
            ys, xs = np.nonzero(body)
            scale = args.height / (ys.max() - ys.min() + 1) / float(np.linalg.norm(r["cam"][:2, 0]))
            feet = ys >= ys.max() - 0.04 * (ys.max() - ys.min())
            anchor = mp.apply(r["cam"], [[xs[feet].mean(), ys.max() + 1]])[0] * scale
        mask = body
        if bat is not None:
            bm = bat_mask(frame, plate, bat[0], bat[1], bat[2], body_h, body, hud)
            # A swung bat is a smear, half sky or wall. Nothing on a bat (black
            # barrel, tan or white handle) or on the hands holding it is bluer
            # or greener than it is red, so such a pixel in the bat's strip is
            # made grey: it reads as a blurred bat, not a pale blue streak.
            frame = frame.copy()
            on = bm > 0
            px = frame[on].astype(np.float32)
            bad = (px[:, 0] > px[:, 2]) | (px[:, 1] > px[:, 2] + 5)
            grey = px[bad] @ np.array([0.114, 0.587, 0.299], np.float32)
            px[bad] = grey[:, None]
            frame[on] = np.clip(px, 0, 255).astype(np.uint8)
            # `cutout_to_game` shrinks the cut-out by its soft edge, about
            # 0.004 of his height each side; a thin bat would lose its middle
            # to that, so it goes in that much fatter.
            mask = body | cv2.dilate(bm, mp.disk(2 * max(1, int(round(0.004 * body_h))) + 1))
        pre_ball = mask.copy() if os.environ.get("BATTER_DUMP") else None
        for bx, by, br in r["balls"]:
            xy = mp.apply(to_full, [[bx, by]])[0]
            # A blob on the bat line away from contact is the swung bat
            # itself (a short smear of it reads as a ball): left alone, or
            # the bat is cut in two.
            if bat is not None and not (args.kind == "swing" and i == events["contact"]):
                u = (bat[1] - bat[0]) / max(np.hypot(*(bat[1] - bat[0])), 1e-6)
                t = np.clip((xy - bat[0]) @ u, -0.05 * body_h, np.hypot(*(bat[1] - bat[0])))
                if np.hypot(*(xy - (bat[0] + u * t))) < 1.5 * bat[2] + br / k_small:
                    continue
            frame, mask = mp.erase_ball(frame, mask, xy, br / k_small)
        if pre_ball is not None and str(n + 1) in os.environ["BATTER_DUMP"].split(","):
            np.savez_compressed(os.path.join(args.out, f".sam_cache/dump_{n + 1}.npz"), pre_ball=pre_ball, mask=mask,
                                balls=np.array([mp.apply(to_full, [[bx, by]])[0].tolist() + [br / k_small]
                                                for bx, by, br in r["balls"]]))
        sprite, origin = mp.cutout_to_game(frame, mask, r["cam"], scale, body_h)
        sprite = despill_green(sprite)
        sprites.append(sprite)
        origins.append(origin)
        if bat is not None:
            g = mp.apply(r["cam"], [bat[0], bat[1]]) * scale - anchor
            bats.append([[round(float(v), 1) for v in g[0]], [round(float(v), 1) for v in g[1]]])
            # As --bat takes it: fractions of the video frame, hands then tip.
            bats_src.append(",".join(f"{v:.4f}" for p in bat[:2]
                                     for v in ((p[0] + cx) / full_shape[1], (p[1] + cy) / full_shape[0])))
        else:
            bats.append(None)
            bats_src.append(None)
        if args.debug:
            debug.append(debug_tile(frame, mask, bat, scenery))
        del r["body"]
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
                    "bat": bats[n], "bat_in_video": bats_src[n]}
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


def debug_tile(frame, mask, bat, scenery, height=400):
    """One frame for debug.png: the cut lit, the rest dimmed, what was
    taken out as scenery in purple and the bat line found in orange."""
    from PIL import Image
    ys, xs = np.nonzero(mask)
    x0, y0 = (max(0, xs.min() - 60), max(0, ys.min() - 60)) if len(ys) else (0, 0)
    x1, y1 = (xs.max() + 60, ys.max() + 60) if len(ys) else frame.shape[1::-1]
    v = frame[y0:y1, x0:x1].copy()
    m, sc = mask[y0:y1, x0:x1], scenery[y0:y1, x0:x1]
    v[m == 0] = (0.35 * v[m == 0]).astype(np.uint8)
    v[sc > 0] = (0.5 * v[sc > 0] + [100, 0, 110]).astype(np.uint8)
    k = height / v.shape[0]
    t = cv2.resize(cv2.cvtColor(v, cv2.COLOR_BGR2RGB), (int(v.shape[1] * k), height), interpolation=cv2.INTER_AREA)
    if bat is not None:
        a, b = (bat[0] - (x0, y0)) * k, (bat[1] - (x0, y0)) * k
        cv2.line(t, (int(a[0]), int(a[1])), (int(b[0]), int(b[1])), (255, 160, 0), 1, cv2.LINE_AA)
    return Image.fromarray(t)


def write_cut_debug(path, tiles):
    """debug.png, and each frame's tile on its own in debug/N.jpg (to set
    beside sprite N when checking it)."""
    from PIL import Image
    folder = os.path.join(os.path.dirname(path), "debug")
    os.makedirs(folder, exist_ok=True)
    for n, t in enumerate(tiles):
        t.save(os.path.join(folder, f"{n + 1}.jpg"), quality=90)
    cols = 8
    h = tiles[0].height
    W = max(sum(t.width for t in tiles[k:k + cols]) for k in range(0, len(tiles), cols))
    sheet = Image.new("RGB", (W, h * ((len(tiles) + cols - 1) // cols)))
    for k in range(0, len(tiles), cols):
        x = 0
        for t in tiles[k:k + cols]:
            sheet.paste(t, (x, h * (k // cols)))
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
