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
from collections import namedtuple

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
    c.add_argument("--edits", default=None, metavar="FILE",
                   help="the frames' hand edits (see compose)")
    c.add_argument("--review", action="store_true",
                   help="also write review/N.jpg: each frame beside its sprite, outlines drawn")
    c.add_argument("--plate-from", action="append", default=[], metavar="DIR",
                   help="another cut of the same camera (same --crop): where he never moves off the scene "
                        "behind him in this clip, use what that one shows")
    c.add_argument("--fresh", action="store_true",
                   help="cut his body out of every frame again (SAM) instead of using OUT/.sam_cache")

    m = sub.add_parser("compose", help="build a cut's sprites again from its analysis (quick), with hand edits",
                       formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    m.add_argument("out", help="the cut's directory")
    m.add_argument("--edits", default=None, metavar="FILE", help="the frames' hand edits")
    m.add_argument("--only", default=None, metavar="N,N,...", help="only these sprites")
    m.add_argument("--review", action="store_true", help="also write review/N.jpg")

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

    # 4. What compose needs, kept in OUT/.work: every frame's camera, pose,
    # ball and bat line, his size and place from the stance, the empty scene.
    first = rows[0]
    body = unpack(first["body"], (ch, cw))
    body &= 1 - scenery_pixels(first["frame"], plate, body, first["kp"], first["body_h"])
    body = tidy(body, first["body_h"])
    # His height and where he stands, from his body alone: the bat sticks
    # up above his helmet in the stance.
    ys, xs = np.nonzero(body)
    scale = args.height / (ys.max() - ys.min() + 1) / float(np.linalg.norm(first["cam"][:2, 0]))
    feet = ys >= ys.max() - 0.04 * (ys.max() - ys.min())
    anchor = mp.apply(first["cam"], [[xs[feet].mean(), ys.max() + 1]])[0] * scale
    sprite_of = {i: n for n, i in enumerate(keys)}
    work = {
        "command": "python -m tools.make_batter_sprites " + " ".join(shlex.quote(a) for a in sys.argv[1:]),
        "video": args.video, "kind": args.kind, "start": args.start, "end": args.end,
        "crop": [cx, cy, cw, ch], "height": args.height, "scale": float(scale), "anchor": anchor.tolist(),
        "events": {k: sprite_of.get(v, None) for k, v in events.items()},
        "camera_unsure_at": [round(float(times[i]), 3) for i in weak],
        "frames": [],
    }
    missing = [k for k, v in work["events"].items() if v is None]
    if missing:
        sys.exit(f"{', '.join(missing)} fell outside the sprites cut; widen --start/--end")
    for r in rows:
        bat = r["bat"]
        work["frames"].append({
            "source_frame": int(src_idx[r["i"]]), "video_time": round(float(times[r["i"]]), 4),
            "body_h": float(r["body_h"]), "cam": r["cam"].tolist(), "kp": r["kp"].tolist(),
            "balls": [mp.apply(to_full, [[bx, by]])[0].tolist() + [br / k_small] for bx, by, br in r["balls"]],
            "bat_auto": None if bat is None else [float(v) for v in (*bat[0], *bat[1], bat[2])],
        })
    work_dir = os.path.join(args.out, ".work")
    os.makedirs(work_dir, exist_ok=True)
    with open(os.path.join(work_dir, "work.json"), "w") as f:
        json.dump(work, f)
    known = plate[..., 0] >= 0
    cv2.imwrite(os.path.join(work_dir, "plate.png"),
                np.dstack([np.clip(plate, 0, 255).astype(np.uint8), known.astype(np.uint8) * 255]))
    rows.clear()
    full.clear()
    compose(args.out, args.edits, review=args.review)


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


# ------------------------------------------------------------------ the bat, drawn
#
# A bat cut out of the video is a smear: fast, it is half sky and wall; still,
# it is cut a pixel or two wide of its edge, and the stadium shows along it.
# So the bat is drawn instead, along the line it lies on in the video (knob
# to end, set by hand where the line found is wrong), shaped and coloured
# like his: a cream handle, a black barrel, lit from above.

# His bat along its length, knob (0) to end (1): (fraction, diameter as a
# fraction of the barrel's).
BAT_PROFILE = np.array([(0.0, 0.72), (0.025, 0.72), (0.05, 0.54), (0.40, 0.58), (0.48, 0.66),
                        (0.58, 0.84), (0.68, 0.97), (0.74, 1.0), (0.975, 1.0), (1.0, 0.86)])
BAT_COLOUR_CHANGE = 0.52  # cream handle to black barrel, on the taper
# Knob to just past his top hand: always drawn behind his hands, which hold it.
BAT_GRIP = 0.2
BAT_WIDTH = 0.031  # the barrel, of his height (body_h), unless set
BAT_KNOB_PAST_HANDS = 0.012  # the knob, past the hands point found, of his height
BAT_LIGHT = np.array([0.0, -0.9, 0.44]) / np.hypot(0.9, 0.44)  # from above, a little in front
PAD = 700  # the canvas past the picture, px, for a bat that leaves it
BAT_TRAIL = 0.3  # of the way back to the last frame's bat, drawn fading behind a moving bat


def draw_bat(shape, knob, tip, width, s_range=(0.0, 1.0), origin=(0, 0)):
    """The bat on a canvas `shape` (h, w), premultiplied RGB + alpha, float32
    0-255. `knob`, `tip` in px of the canvas (offset by `origin`), `width`
    its barrel. Only the part from s_range[0] to s_range[1] of its length."""
    out = np.zeros(tuple(shape[:2]) + (4,), np.float32)
    knob = np.asarray(knob, float) - origin
    tip = np.asarray(tip, float) - origin
    L = float(np.hypot(*(tip - knob)))
    if L < 2 or width < 1:
        return out
    u = (tip - knob) / L
    n = np.array([-u[1], u[0]])
    r = 0.5 * width + 2
    lo, hi = np.minimum(knob, tip) - r, np.maximum(knob, tip) + r
    x0, y0 = max(0, int(lo[0])), max(0, int(lo[1]))
    x1, y1 = min(shape[1], int(hi[0]) + 2), min(shape[0], int(hi[1]) + 2)
    if x1 <= x0 or y1 <= y0:
        return out
    yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
    dx, dy = xx - knob[0], yy - knob[1]
    along = dx * u[0] + dy * u[1]
    across = dx * n[0] + dy * n[1]
    s = along / L
    rad = 0.5 * width * np.interp(s, BAT_PROFILE[:, 0], BAT_PROFILE[:, 1])
    cov = np.clip(rad - np.abs(across) + 0.5, 0, 1)
    cov *= np.clip(along + 0.5, 0, 1) * np.clip(L - along + 0.5, 0, 1)
    if s_range[0] > 0:
        cov *= np.clip((s - s_range[0]) * L + 0.5, 0, 1)
    if s_range[1] < 1:
        cov *= np.clip((s_range[1] - s) * L + 0.5, 0, 1)
    v = np.clip(across / np.maximum(rad, 0.5), -1, 1)
    z = np.sqrt(1 - v * v)
    lit = np.clip(v * (n[0] * BAT_LIGHT[0] + n[1] * BAT_LIGHT[1]) + z * BAT_LIGHT[2], 0, 1)
    barrel = np.array([16, 16, 18], np.float32) + np.array([110, 110, 106], np.float32) * lit[..., None] ** 1.4
    handle = np.array([128, 106, 84], np.float32) + np.array([135, 140, 132], np.float32) * lit[..., None]
    mix = np.clip((s - BAT_COLOUR_CHANGE) * L / 1.5 + 0.5, 0, 1)[..., None]
    col = np.clip(handle * (1 - mix) + barrel * mix, 0, 255)
    out[y0:y1, x0:x1, :3] = col * cov[..., None]
    out[y0:y1, x0:x1, 3] = cov * 255
    return out


def over(top, under):
    """Premultiplied `top` over `under` (float32, alpha 0-255)."""
    return top + under * (1 - top[..., 3:4] / 255.0)


def lerp_bat(a, b, t):
    """The bat between two poses (knob, tip, width): the knob moves straight,
    the bat turns and grows about it."""
    ka, ta, wa = np.asarray(a[0], float), np.asarray(a[1], float), a[2]
    kb, tb, wb = np.asarray(b[0], float), np.asarray(b[1], float), b[2]
    da, db = ta - ka, tb - kb
    ang_a, ang_b = math.atan2(da[1], da[0]), math.atan2(db[1], db[0])
    dang = (ang_b - ang_a + math.pi) % (2 * math.pi) - math.pi
    ang = ang_a + t * dang
    ln = (1 - t) * np.hypot(*da) + t * np.hypot(*db)
    k = (1 - t) * ka + t * kb
    return k, k + ln * np.array([math.cos(ang), math.sin(ang)]), (1 - t) * wa + t * wb


def bat_with_trail(shape, pose, prev, trail, s_range, origin=(0, 0)):
    """The bat at `pose`, and fading behind it, where it was coming from:
    `trail` of the way back to `prev` (the last frame's pose)."""
    out = np.zeros(tuple(shape[:2]) + (4,), np.float32)
    if prev is not None and trail > 0:
        # A bat turned far since the last frame trails only its last 20
        # degrees: a wide fan reads as a fan, not as speed.
        da, db = np.asarray(prev[1]) - prev[0], np.asarray(pose[1]) - pose[0]
        turn = abs((math.atan2(db[1], db[0]) - math.atan2(da[1], da[0]) + math.pi) % (2 * math.pi) - math.pi)
        trail = min(trail, math.radians(20) / max(turn, 1e-6))
        move = max(np.hypot(*(np.asarray(pose[1]) - prev[1])), np.hypot(*(np.asarray(pose[0]) - prev[0])))
        # Only a bat that moved more than twice its width since the last
        # frame leaves a trail: a slow bat is sharp in the video too.
        # Steps close enough that the trail reads as a smear, not a fan of bats.
        steps = int(np.clip(trail * move / max(0.12 * pose[2], 1), 16, 80)) if move > 2 * pose[2] else 0
        for k in range(steps, 0, -1):  # oldest first
            p = lerp_bat(prev, pose, 1 - trail * k / steps)
            layer = draw_bat(shape, *p, s_range=s_range, origin=origin)
            out = over(layer * (min(0.2, 3.0 / steps) * (1 - k / (steps + 1))), out)
    return over(draw_bat(shape, *pose, s_range=s_range, origin=origin), out)


# ------------------------------------------------------------------ compose

def polygons_mask(shape, polys):
    m = np.zeros(shape[:2], np.uint8)
    for p in polys or ():
        cv2.fillPoly(m, [np.round(np.asarray(p, float)).astype(np.int32)], 1)
    return m


def fill_colours(rgb, known, todo):
    """`rgb` (float32) with the pixels in `todo` coloured from the `known`
    pixels near them (normalised blur, wider until every one is reached)."""
    ys, xs = np.nonzero(todo)
    if not len(ys):
        return rgb
    pad = 40
    y0, y1 = max(0, ys.min() - pad), min(rgb.shape[0], ys.max() + pad + 1)
    x0, x1 = max(0, xs.min() - pad), min(rgb.shape[1], xs.max() + pad + 1)
    reg = rgb[y0:y1, x0:x1]
    k = known[y0:y1, x0:x1].astype(np.float32)
    t = todo[y0:y1, x0:x1] > 0
    res = reg.copy()
    left = t.copy()
    sigma = 1.5
    while left.any() and sigma < 200:
        w = cv2.GaussianBlur(k, (0, 0), sigma)
        c = cv2.GaussianBlur(reg * k[..., None], (0, 0), sigma)
        ok = left & (w > 1e-3)
        res[ok] = c[ok] / w[ok][:, None]
        left &= ~ok
        sigma *= 2
    out = rgb.copy()
    out[y0:y1, x0:x1][t] = res[t]
    return out


# Gaps inside him no bigger than these (of his height, squared) are filled:
# specks of scenery with his colours, gaps in his upper body with shadow.
HOLE_SPECK = 0.0001
HOLE_GAP = 0.003
SHADE = 0.35  # how dark the shadow filling a gap is, of his colours round it


def snap_edge(rgb, plate_rgb, m, depth=6):
    """Pull his outline in to where he really ends: a pixel in the outer
    `depth` px of the cut-out that is nearer the scene behind it than his
    colours just inside is scenery (a blurred edge of sky or wall the cut
    took in), and goes. Only where the scene behind is known."""
    core = cv2.erode(m, mp.disk(2 * depth + 1))
    band = m & (1 - core)
    known = plate_rgb[..., 0] >= 0
    band &= known.astype(np.uint8)
    if not band.any() or not core.any():
        return m
    inner = fill_colours(rgb, core, band)
    ys, xs = np.nonzero(band)
    to_bg = np.abs(rgb[ys, xs] - plate_rgb[ys, xs]).sum(axis=1)
    to_him = np.abs(rgb[ys, xs] - inner[ys, xs]).sum(axis=1)
    out = m.copy()
    drop = to_bg < to_him
    out[ys[drop], xs[drop]] = 0
    # Only what is cut off from his core by that: a stray pixel kept in the
    # band would be a speck.
    return cv2.morphologyEx(out, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)) | core


def small_holes(m, max_area):
    """Enclosed gaps in a mask (not reaching its canvas's edge) no bigger
    than `max_area` px."""
    n, lab, st, _ = cv2.connectedComponentsWithStats((1 - m).astype(np.uint8), connectivity=4)
    H, W = m.shape
    out = np.zeros_like(m)
    for j in range(1, n):
        x, y, w, h, a = st[j]
        if a <= max_area and x > 0 and y > 0 and x + w < W and y + h < H:
            out[lab == j] = 1
    return out


def read_frames(video, wanted):
    """(source frame number, BGR frame) for each wanted frame, in order,
    decoding the clip once."""
    wanted = sorted(set(wanted))
    cap = cv2.VideoCapture(video)
    i = 0
    for w in wanted:
        while i < w:
            cap.grab()
            i += 1
        ok, fr = cap.read()
        i += 1
        if not ok:
            sys.exit(f"{video}: no frame {w}")
        yield w, fr
    cap.release()


def load_edits(path):
    """The edits file: {"settings": {...}, "frames": {"N": {...}}}. Per frame
    (px of the clip's picture):
      "bat": {"knob": [x, y], "tip": [x, y], "w": barrel px, "layer": "back"
             | "front", "trail": 0-1, "over": [polygons where he is in front
             of a front bat], "under": [polygons where a back bat is in front
             of him]}, or null for no bat;
      "erase", "add": polygons taken out of / put into his cut-out;
      "paint": polygons filled with his colours round them; "shade": with
             shadow;
      "holes", "gaps": the largest gap filled as a speck / with shadow (px);
      "snap": false to keep the cut's outline as SAM drew it.
    Settings: "smooth_bat": frames to average the bat found over (a slow
    bat, as in the take, wobbles otherwise)."""
    if not path:
        return {}, {}
    with open(path) as f:
        e = json.load(f)
    frames = {}
    # A key "A-B" applies to sprites A to B; a sprite's own key, after it,
    # adds to that (its "bat" merged into the range's).
    items = sorted(e.get("frames", {}).items(), key=lambda kv: "-" not in kv[0])
    for key, v in items:
        a, _, b = key.partition("-")
        for n in range(int(a), int(b or a) + 1):
            f = frames.setdefault(n, {})
            for k, val in v.items():
                if k == "bat" and isinstance(val, dict) and isinstance(f.get("bat"), dict):
                    f["bat"] = {**f["bat"], **val}
                elif k in ("erase", "add", "paint", "shade") and k in f:
                    f[k] = f[k] + val
                else:
                    f[k] = val
    return frames, e.get("settings", {})


def smooth_found_bats(poses, window):
    """The bat lines found (not those set by hand) averaged over `window`
    frames of found lines."""
    if window <= 1:
        return poses
    out = list(poses)
    found = [n for n, p in enumerate(poses) if p is not None and not p.by_hand]
    for k, n in enumerate(found):
        near = [found[j] for j in range(max(0, k - window // 2), min(len(found), k + window // 2 + 1))
                if abs(found[j] - n) <= window // 2]
        knob = np.mean([poses[j].line[0] for j in near], axis=0)
        tip = np.mean([poses[j].line[1] for j in near], axis=0)
        out[n] = poses[n]._replace(line=(knob, tip, poses[n].line[2]))
    return out


def bat_length(poses, work):
    """His bat's length in the picture: the longest found that lies well
    inside it (a bat swung across the picture shows its whole length)."""
    cx, cy, cw, ch = work["crop"]
    ls = []
    for p in poses:
        if p is None:
            continue
        k, t, _ = p.line
        if 20 < t[0] < cw - 20 and 0.075 * ch < t[1] < ch - 20:
            ls.append(float(np.hypot(*(t - k))))
    return float(np.percentile(ls, 90)) if ls else None


def whole_bats(poses, work):
    """A bat found running off the top of the picture, or into the score
    bar, ends there; it is drawn its whole length."""
    L = bat_length(poses, work)
    if L is None:
        return poses
    cx, cy, cw, ch = work["crop"]
    x0, y0, x1, y1 = HUD_BOX
    out = list(poses)
    for n, p in enumerate(poses):
        if p is None or p.by_hand:
            continue
        k, t, w = p.line
        cut_off = t[1] < 20 or t[0] < 20 or t[0] > cw - 20 or (
            x0 * cw <= t[0] <= x1 * cw and t[1] <= y1 * ch + 12)
        d = float(np.hypot(*(t - k)))
        if cut_off and d < L:
            out[n] = p._replace(line=(k, k + (t - k) * L / max(d, 1e-6), w))
    return out


def fill_bat_gaps(poses, work, edits, longest=8):
    """A bat not found for a few frames between two that are (it is a blur,
    or out of the picture) drawn between them: its knob at his hands (the
    pose model's wrists), turned and lengthened evenly from one to the
    other. Not in frames whose bat is set to none by hand."""
    out = list(poses)
    have = [n for n, p in enumerate(poses) if p is not None]
    for a, b in zip(have, have[1:]):
        if b - a < 2 or b - a - 1 > longest or a == 0:
            continue
        for n in range(a + 1, b):
            if n + 1 in edits and edits[n + 1].get("bat", {}) is None:
                continue
            f = (n - a) / (b - a)
            k, t, w = lerp_bat(poses[a].line, poses[b].line, f)
            kp = np.array(work["frames"][n]["kp"])
            wr = kp[[L_WRIST, R_WRIST]]
            ok = wr[:, 2] > 0.3
            if ok.any():
                knob = wr[ok, :2].mean(axis=0)
                t, k = knob + (t - k), knob
            out[n] = poses[a]._replace(line=(k, t, w), by_hand=False, w_set=True, trail=poses[a].trail)
    return out


def measure_bat_widths(work, poses, window=5):
    """The barrel's width in the picture, where it isn't set by hand: the
    run of dark pixels across the barrel near its end, over a few frames
    (a sharp, dark barrel against a lighter scene, as in the take)."""
    cx, cy, cw, ch = work["crop"]
    want = {fw["source_frame"]: n for n, fw in enumerate(work["frames"]) if poses[n] is not None
            and not poses[n].w_set}
    widths = {}
    for src, fr in read_frames(work["video"], want):
        n = want[src]
        g = cv2.cvtColor(fr[cy:cy + ch, cx:cx + cw], cv2.COLOR_BGR2GRAY).astype(np.float32)
        k, t, w0 = poses[n].line
        L = float(np.hypot(*(t - k)))
        u = (t - k) / max(L, 1e-6)
        nn = np.array([-u[1], u[0]])
        reach = int(1.5 * w0)
        runs = []
        for s in np.linspace(0.78, 0.93, 8):
            p = k + u * s * L
            pts = np.round(p + np.outer(np.arange(-reach, reach + 1), nn)).astype(int)
            ok = (pts[:, 0] >= 0) & (pts[:, 0] < g.shape[1]) & (pts[:, 1] >= 0) & (pts[:, 1] < g.shape[0])
            if not ok.all():
                continue
            dark = g[pts[:, 1], pts[:, 0]] < 110
            if not dark[reach - 3:reach + 4].any():
                continue
            i0 = i1 = reach
            while i0 > 0 and dark[i0 - 1]:
                i0 -= 1
            while i1 < 2 * reach and dark[i1 + 1]:
                i1 += 1
            if 0 < i0 and i1 < 2 * reach:
                runs.append(i1 - i0 + 1)
        if len(runs) >= 4:
            widths[n] = float(np.clip(np.median(runs), 0.6 * w0, 1.8 * w0))
    out = list(poses)
    for n in widths:
        near = [widths[j] for j in range(n - window // 2, n + window // 2 + 1) if j in widths]
        out[n] = poses[n]._replace(line=(poses[n].line[0], poses[n].line[1], float(np.median(near))))
    return out


BatPose = namedtuple("BatPose", "line layer trail over under grip w_set by_hand")


def bat_pose(fw, edit):
    """This frame's bat: ((knob, tip, width), layer, trail, over, under) in
    px of the clip's picture, or None. From the edits file, else from the
    line found (knob a little past the hands)."""
    b = edit.get("bat", {})
    if b is None:
        return None
    if "knob" in b:
        knob, tip = np.array(b["knob"], float), np.array(b["tip"], float)
    elif fw["bat_auto"] is not None:
        hx, hy, tx, ty, _ = fw["bat_auto"]
        h, tip = np.array([hx, hy]), np.array([tx, ty])
        u = (tip - h) / max(np.hypot(*(tip - h)), 1e-6)
        knob = h - u * BAT_KNOB_PAST_HANDS * fw["body_h"]
    else:
        return None
    return BatPose((knob, tip, float(b.get("w", BAT_WIDTH * fw["body_h"]))), b.get("layer", "back"),
                   float(b.get("trail", BAT_TRAIL)), b.get("over"), b.get("under"), float(b.get("grip", BAT_GRIP)),
                   "w" in b, "knob" in b)


def compose(out_dir, edits_path=None, only=None, review=False):
    """Build a cut's sprites from what `cut` worked out (OUT/.work): his
    body (SAM, less the scenery behind him, less the ball), changed by hand
    in the edits file, and the bat drawn. Quick: a frame's edits can be
    tried out with --only N."""
    from PIL import Image
    work_dir = os.path.join(out_dir, ".work")
    with open(os.path.join(work_dir, "work.json")) as f:
        work = json.load(f)
    img = cv2.imread(os.path.join(work_dir, "plate.png"), cv2.IMREAD_UNCHANGED)
    plate = np.where(img[..., 3:] > 0, img[..., :3].astype(np.float32), -1.0)
    cx, cy, cw, ch = work["crop"]
    scale, anchor = work["scale"], np.array(work["anchor"])
    frames = work["frames"]
    edits, settings = load_edits(edits_path)
    cache_dir = os.path.join(out_dir, ".sam_cache")
    with open(os.path.join(cache_dir, "index.json")) as f:
        cache = json.load(f)
    meta_path = os.path.join(out_dir, "cut.json")
    old = None
    if only:
        with open(meta_path) as f:
            old = json.load(f)
    todo = set(range(1, len(frames) + 1)) if not only else set(only)
    poses = [bat_pose(fw, edits.get(n + 1, {})) for n, fw in enumerate(frames)]
    poses = whole_bats(poses, work)
    if settings.get("fill_gaps", True):
        poses = fill_bat_gaps(poses, work, edits)
    poses = smooth_found_bats(poses, settings.get("smooth_bat", 1))
    if settings.get("measure_width"):
        poses = measure_bat_widths(work, poses)
    contact = work["events"].get("contact")
    if review:
        os.makedirs(os.path.join(out_dir, "review"), exist_ok=True)
    entries = {}
    by_src = {fw["source_frame"]: n for n, fw in enumerate(frames) if n + 1 in todo}
    for src, frame in read_frames(work["video"], by_src):
        n = by_src[src]
        fw, edit = frames[n], edits.get(n + 1, {})
        frame = frame[cy:cy + ch, cx:cx + cw]
        body_h = fw["body_h"]
        cam = np.array(fw["cam"])
        kp = np.array(fw["kp"])
        c = cache[str(src)]
        m = cv2.imread(os.path.join(cache_dir, f"{src}.png"), cv2.IMREAD_GRAYSCALE)
        body = np.zeros((ch, cw), np.uint8)
        body[c["at"][1]:c["at"][1] + m.shape[0], c["at"][0]:c["at"][0] + m.shape[1]] = m > 127
        body &= 1 - scenery_pixels(frame, plate, body, kp, body_h)
        body = tidy(body, body_h)
        pose = poses[n]
        for bx, by, br in fw["balls"]:
            # A blob on the bat line away from contact is the bat's own
            # smear, and must not cut his gloves; the ball is never in his
            # body otherwise except where it passes in front of him.
            if pose is not None and n != contact:
                k, t, w = pose.line
                u = (t - k) / max(np.hypot(*(t - k)), 1e-6)
                q = k + u * np.clip((np.array([bx, by]) - k) @ u, 0, np.hypot(*(t - k)))
                if np.hypot(bx - q[0], by - q[1]) < w + br:
                    continue
            frame, body = mp.erase_ball(frame, body, (bx, by), br)
        rgb = frame[..., ::-1].astype(np.float32)
        if pose is not None and edit.get("strip_bat", True):
            # The real bat where SAM took it in with him (a smear of it beside
            # the drawn one): thin pieces of him along the bat, past his grip.
            (k, t, w), grip_s = pose.line, pose.grip
            strip = np.zeros_like(body)
            a = k + (grip_s + 0.1) * (t - k)
            cv2.line(strip, tuple(int(v) for v in a), tuple(int(v) for v in t + 0.05 * (t - k)), 1,
                     max(3, int(1.8 * w)))
            thick = cv2.morphologyEx(body, cv2.MORPH_OPEN, mp.disk(mp.odd(1.5 * w)))
            body &= 1 - (strip & (1 - thick))
        body &= 1 - polygons_mask(body.shape, edit.get("erase"))
        body |= polygons_mask(body.shape, edit.get("add"))
        if edit.get("snap", True):
            for _ in range(5):  # a blurred gap can be wider than one pass
                snapped = snap_edge(rgb, plate[..., ::-1], body)
                if (snapped == body).all():
                    break
                body = snapped
        paint = polygons_mask(body.shape, edit.get("paint"))
        shade = polygons_mask(body.shape, edit.get("shade"))
        # Specks of the scene left inside him are painted over; small gaps
        # he closes round in his upper body (sky between his arm and his
        # helmet, his forearm and his shoulder) are filled with shadow: on
        # the game's black a hole there reads as a flaw, not as daylight.
        paint |= small_holes(body | paint | shade, edit.get("holes", HOLE_SPECK * body_h * body_h))
        hips = kp[[L_HIP, R_HIP]]
        belt = hips[hips[:, 2] > 0.3, 1].mean() if (hips[:, 2] > 0.3).any() else body.shape[0]
        gaps = small_holes(body | paint | shade, edit.get("gaps", HOLE_GAP * body_h * body_h)) & (1 - paint)
        gaps[int(belt):] = 0
        shade |= gaps
        body |= paint | shade
        if paint.any() or shade.any():
            fill = paint | shade
            # From well inside him: the cut's edge round a gap is half sky.
            rgb = fill_colours(rgb, cv2.erode(body & (1 - fill), mp.disk(9)), fill)
            rgb[shade > 0] *= SHADE
        # The outline's colours from inside him: the soft edge left after
        # shrinking then carries no sky, grass or wall.
        core = cv2.erode(body, mp.disk(5))
        rgb = fill_colours(rgb, core, body & (1 - core))
        a = cv2.GaussianBlur(body.astype(np.float32), (0, 0), 0.6)
        # The canvas reaches PAD px past the picture: the bat swung over his
        # head leaves the top of it, and is drawn whole all the same.
        P = PAD
        layers = {"body": np.pad(np.dstack([rgb * a[..., None], a * 255.0]), ((P, P), (P, P), (0, 0)))}
        shape = layers["body"].shape
        cam_p = cam @ np.array([[1, 0, -P], [0, 1, -P], [0, 0, 1]], float)
        bat_entry = None
        if pose is not None:
            (k, t, w), layer, trail, over_p, under_p, grip_s = pose[:6]
            # Sprite 1 is the stance, from earlier in the clip: no trail from it.
            prev = poses[n - 1].line if n > 1 and poses[n - 1] is not None and n != contact else None
            grip = bat_with_trail(shape, (k, t, w), prev, trail, (0.0, grip_s), origin=(-P, -P))
            rest = bat_with_trail(shape, (k, t, w), prev, trail, (grip_s, 1.0), origin=(-P, -P))
            flip = np.pad(polygons_mask(body.shape, over_p if layer == "front" else under_p),
                          P).astype(np.float32)[..., None]
            if layer == "front":
                front, back = rest * (1 - flip), rest * flip
            else:
                front, back = rest * flip, rest * (1 - flip)
            layers["grip"], layers["back"], layers["front"] = grip, back, front
            g = mp.apply(cam, [k + grip_s * (t - k), t]) * scale - anchor
            bat_entry = {"bat": [[round(float(v), 1) for v in g[0]], [round(float(v), 1) for v in g[1]]],
                         "bat_spec": {"knob": [round(float(v), 1) for v in k], "tip": [round(float(v), 1) for v in t],
                                      "w": round(float(w), 1), "layer": layer}}
        sprite, origin, parts = layers_to_game(layers, cam_p, scale, body_h)
        offset = [int(round(origin[0] - anchor[0])), int(round(origin[1] - anchor[1]))]
        Image.fromarray(sprite, "RGBA").save(os.path.join(out_dir, f"{n + 1}.png"))
        e = {"sprite": n + 1, "source_frame": src, "video_time": fw["video_time"], "offset": offset,
             "size": [int(sprite.shape[1]), int(sprite.shape[0])], "bat": None, "bat_spec": None}
        if bat_entry:
            e.update(bat_entry)
        if n == contact and pose is not None:
            e["contact_layers"] = contact_layers(out_dir, parts, origin, anchor, pose, cam, scale)
        entries[n] = e
        if review:
            write_review_tile(os.path.join(out_dir, "review", f"{n + 1}.jpg"),
                              np.pad(frame, ((P, P), (P, P), (0, 0))), np.pad(body, P), layers, sprite)
        print(f"  {n + 1}/{len(frames)} {sprite.shape[1]}x{sprite.shape[0]}"
              f"{'' if pose is not None else ' (no bat)'}", flush=True)

    meta = {k: work[k] for k in ("command", "video", "kind", "start", "end", "crop", "height", "events",
                                 "camera_unsure_at")}
    meta["edits"] = edits_path
    meta["frames"] = [entries.get(n, old["frames"][n] if old else None) for n in range(len(frames))]
    with open(meta_path, "w") as f:
        json.dump(meta, f, indent=1)
    sprites = [np.array(Image.open(os.path.join(out_dir, f"{n + 1}.png"))) for n in range(len(frames))]
    write_cut_sheet(os.path.join(out_dir, "sheet.png"), sprites, meta)
    print(f"wrote {len(todo)} sprites, cut.json and sheet.png to {out_dir}")


def to_game(prem, t, size, scale):
    warped = cv2.warpAffine(prem, t[:2], size, flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    gw, gh = max(1, round(warped.shape[1] * scale)), max(1, round(warped.shape[0] * scale))
    return cv2.resize(warped, (gw, gh), interpolation=cv2.INTER_AREA)


def layers_to_game(layers, cam, scale, body_h):
    """Warp the layers (premultiplied, in px of the clip's picture) into
    first-frame coordinates and shrink them to game size, give his body a
    crisp outline, and put the bat behind and in front of him. Returns the
    RGBA sprite (tight-cropped), its top-left in game px, and the layers at
    game size on the sprite's canvas (for the contact frame's split)."""
    alpha = sum(l[..., 3] for l in layers.values())
    ys, xs = np.nonzero(alpha > 0)
    pad = int(0.03 * body_h) + 8
    H, W = alpha.shape
    px0, py0 = max(0, xs.min() - pad), max(0, ys.min() - pad)
    px1, py1 = min(W, xs.max() + pad + 1), min(H, ys.max() + pad + 1)
    corners = np.array([[px0, py0], [px1, py0], [px0, py1], [px1, py1]], np.float64)
    wc = mp.apply(cam, corners)
    wx0, wy0 = np.floor(wc.min(0)).astype(int)
    wx1, wy1 = np.ceil(wc.max(0)).astype(int)
    t = np.array([[1, 0, -wx0], [0, 1, -wy0], [0, 0, 1]], np.float64) @ cam @ \
        np.array([[1, 0, px0], [0, 1, py0], [0, 0, 1]], np.float64)
    size = (int(wx1 - wx0), int(wy1 - wy0))
    small = {k: to_game(np.ascontiguousarray(v[py0:py1, px0:px1]), t, size, scale) for k, v in layers.items()}
    b = small["body"]
    a = np.clip(b[..., 3] / 255.0, 0, 1)
    rgb = b[..., :3] / np.maximum(a[..., None], 1e-6)
    # A crisp outline with about a pixel of anti-aliasing.
    a = np.clip((a - 0.2) / 0.6, 0, 1)
    a[a < 0.06] = 0
    solid = (a > 0.3).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(solid, connectivity=8)
    if n > 1:  # specks at game size
        big = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
        for j in range(1, n):
            if j != big and st[j, cv2.CC_STAT_AREA] < 8:
                a[lab == j] = 0
    a[cv2.dilate((a > 0.3).astype(np.uint8), np.ones((3, 3), np.uint8)) == 0] = 0
    rgb[..., 1] = np.minimum(rgb[..., 1], np.maximum(rgb[..., 0], rgb[..., 2]))  # no green fringe
    body = np.dstack([rgb * a[..., None], a * 255.0])
    out = body
    if "grip" in small:
        out = over(small["front"], over(out, over(small["back"], small["grip"])))
    a = np.clip(out[..., 3] / 255.0, 0, 1)
    sprite = np.dstack([np.clip(out[..., :3] / np.maximum(a[..., None], 1e-6), 0, 255), a * 255]).astype(np.uint8)
    ys, xs = np.nonzero(sprite[..., 3])
    x0, y0, x1, y1 = xs.min(), ys.min(), xs.max() + 1, ys.max() + 1
    parts = {"body": body, **{k: v for k, v in small.items() if k != "body"}}
    parts = {k: v[y0:y1, x0:x1] for k, v in parts.items()}
    return sprite[y0:y1, x0:x1].copy(), (wx0 * scale + x0, wy0 * scale + y0), parts


def contact_layers(out_dir, parts, origin, anchor, pose, cam, scale):
    """The contact frame in two layers for the game, which turns and
    stretches the bat a little about his hands to meet the ball: him with
    the bat's grip (behind his hands), and the rest of the bat drawn lying
    flat, pointing right, from the grip on."""
    from PIL import Image
    (k, t, w), grip_s = pose.line, pose.grip
    out = over(parts["body"], parts["grip"])
    a = np.clip(out[..., 3] / 255.0, 0, 1)
    him = np.dstack([np.clip(out[..., :3] / np.maximum(a[..., None], 1e-6), 0, 255), a * 255]).astype(np.uint8)
    Image.fromarray(him, "RGBA").save(os.path.join(out_dir, "contact_body.png"))
    # The game turns and stretches the bat about his hands (where his
    # fists close round it, just past the knob), as the swing turns it;
    # the picture of it starts at the grip, past his top hand.
    hands_s = min(grip_s, 0.06)
    g = mp.apply(cam, [k, k + hands_s * (t - k), t]) * scale
    kg = scale * float(np.linalg.norm(cam[:2, 0]))
    length = float(np.hypot(*(g[2] - g[1])))
    full = float(np.hypot(*(g[2] - g[0])))
    wg = w * kg
    half = int(math.ceil(0.5 * wg)) + 3
    pad = 3
    canvas = (2 * half + 1, int(math.ceil(length)) + pad + 3)
    flat = draw_bat(canvas, (pad - hands_s * full, half), (pad + length, half), wg, s_range=(grip_s, 1.0))
    fa = np.clip(flat[..., 3] / 255.0, 0, 1)
    flat = np.dstack([np.clip(flat[..., :3] / np.maximum(fa[..., None], 1e-6), 0, 255), fa * 255]).astype(np.uint8)
    Image.fromarray(flat, "RGBA").save(os.path.join(out_dir, "contact_bat.png"))
    hands = (g[1] - anchor).tolist()
    angle = math.degrees(math.atan2(g[2][1] - g[1][1], g[2][0] - g[1][0]))
    return {"body": {"file": "contact_body.png",
                     "offset": [int(round(origin[0] - anchor[0])), int(round(origin[1] - anchor[1]))]},
            "bat": {"file": "contact_bat.png", "pivot": [pad, half], "hands": [round(v, 1) for v in hands],
                    "length": round(length, 1), "angle_deg": round(angle, 2)}}


def write_review_tile(path, frame, body, layers, sprite, height=560):
    """For checking a frame by eye: the picture with his outline (magenta)
    and the drawn bat's outline (cyan), beside the sprite on black at the
    same size."""
    alpha = sum(l[..., 3] for l in layers.values())
    ys, xs = np.nonzero(alpha > 0)
    x0, y0 = max(0, xs.min() - 30), max(0, ys.min() - 30)
    x1, y1 = min(frame.shape[1], xs.max() + 31), min(frame.shape[0], ys.max() + 31)
    v = frame[y0:y1, x0:x1].copy()
    edge = cv2.morphologyEx(body[y0:y1, x0:x1], cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    v[edge > 0] = (255, 0, 255)
    if "front" in layers:
        bat = ((layers["front"][..., 3] + layers["back"][..., 3] + layers["grip"][..., 3])[y0:y1, x0:x1]
               > 128).astype(np.uint8)
        bedge = cv2.morphologyEx(bat, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
        v[bedge > 0] = (255, 255, 0)
    k = height / v.shape[0]
    v = cv2.resize(v, (int(v.shape[1] * k), height), interpolation=cv2.INTER_AREA)
    s = sprite.astype(np.float32)
    s = (s[..., 2::-1] * (s[..., 3:] / 255.0)).astype(np.uint8)
    ks = height / s.shape[0]
    s = cv2.resize(s, (int(s.shape[1] * ks), height), interpolation=cv2.INTER_LINEAR)
    cv2.imwrite(path, np.hstack([v, np.full((height, 4, 3), 90, np.uint8), s]), [cv2.IMWRITE_JPEG_QUALITY, 92])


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
        cl = m["frames"][contact].get("contact_layers")
        if cl is None:
            sys.exit(f"{name}: the contact frame has no bat layers; compose it again with its bat")
        Image.open(os.path.join(m["dir"], cl["body"]["file"])).save(os.path.join(args.out, f"{name}_contact_body.png"))
        Image.open(os.path.join(m["dir"], cl["bat"]["file"])).save(os.path.join(args.out, f"{name}_contact_bat.png"))
        layers = {"body": {"file": f"{name}_contact_body.png", "offset": cl["body"]["offset"]},
                  "bat": dict(cl["bat"], file=f"{name}_contact_bat.png")}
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
    elif args.cmd == "compose":
        compose(args.out, args.edits, [int(v) for v in args.only.split(",")] if args.only else None, args.review)
    else:
        bank(args)


if __name__ == "__main__":
    main()
