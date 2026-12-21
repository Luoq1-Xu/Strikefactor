# Unified Review

Implemented in the working tree. One workspace hosts PitchViz, swing analysis,
and original ball/fielding playback.

Pitch flight (T) was moved back **out** of the workspace. It is the quick glance
— one keypress swaps to the full-screen `VisualizationState` and the same key
swaps back — while PitchViz is the analytical, configurable view that lives
here. T is therefore not a Review shortcut: it neither opens the workspace nor
switches its view, and the workspace has no Pitch Flight tab.

## Interaction contract

V, R and F (or their remapped keys) enter the workspace at the corresponding
view. V opens history; R/F find the latest eligible swing/recorded play. The
three keys on the completed-play screen instead target **that pitch**, including when its
fielding recording is unavailable. Inside Review the keys only change the view,
never the pitch. Escape/Enter close without advancing gameplay.

History rows focus a pitch; checkboxes independently select comparison pitches.
Type and inning/session filters affect the list, not existing checkmarks. Select
Filtered is additive; Clear is global. Up/Down navigate the filtered list; the
mouse wheel scrolls it. Hide List gives the active view the full content column.
Missing recordings are explained, not replaced with the latest unrelated clip.
The focused pitch number, pitcher, type, velocity, result and pre-pitch count
remain visible above every view.

Shared transport: play/pause, restart, seekable timeline with event snapping,
previous/next event, three view-specific speeds and loop. Space restarts from a
finished clip. Left/Right scrub in source-time increments, Home/End seek to the
boundaries, 1/2/3 choose the labelled speed. Tab or the camera button cycles
Swing's side, overhead and umpire (behind-the-plate) views without resetting
playback. Swing's transport also has a frame hold and a ramp: playing through
contact (on a miss, the frame the miss is read on) dwells there for one
wall-clock second (Space during it pauses on that frame; a seek onto it does
not hold again; every loop pass does), and from there the rate eases from the
chosen speed up to 1× over 200 ms of pitch time, so a fly ball's flight is not
a minute long at 1/12×. Remapped view shortcuts win over local transport shortcuts (except
close), and all those controls remain available as buttons. The workspace prints
no key hints and no clock line, and Swing's picture carries no camera or plate
captions.

Each view retains its own playback position, speed and loop state when switching
away and back. Changing the focused pitch does not restart a trajectory
comparison. Reopening the workspace starts fresh playback; closing releases
adapter references so they cannot defeat recording eviction.

## Data ownership

- `gameplay/review_record.py`: frozen `ReviewRecord` and timestamped `PitchPoint`.
  Metadata includes the committed hand, count, bases and inning/session scope.
  Payloads are the existing pitch trajectory object, optional `SwingRecord`, and
  optional `FieldingRecord`—not copies of their physical models. A batted
  swing's `SwingRecord.flight` is `gameplay/batted_flight.BattedFlight`, read
  off the `HitAnimation` that flew the ball (`replay_flight`): its track, arc
  and pacing, the launch a grounder's first bounce is found from, the fence's
  verdict on it (`park.OUT_OF_PARK` / `park.OFF_THE_WALL`), and when the net
  stopped a foul in the air. Where it meets the fence is the flight's own
  geometry (`BattedFlight.fence_s`), with the park laid out from the track's
  origin as the field lays it out from the plate. The bat's finish after the clip's
  frame is `bat_path.SwingFinish`, which is the engine's swing up to that frame
  and is never swept by `bat_contact`.
- `gameplay/review_store.py`: session-local identity, publication, latest-eligible
  lookup, ABS metadata revisions and fielding retention. IDs are allocated before
  the pitch is played, as `(session generation, sequence)`. They are independent
  of database IDs, list offsets and the old fielding-only play counter.
- `PitchSimulation._publish_review()`: builds once after the result settles.
  Animated plays publish immediately after their one completion callback, before
  Continue; unanimated results publish at cleanup. Calling it again is a no-op.
  It never calls cleanup, scores a play, trains AI, draws randomness or logs a
  database row. Cleanup still owns those effects. The old `last_swing` and
  `last_fielding_play` values are compatibility aliases, not join keys.
- Taken pitches still retain their pitch trajectory. Fouls retain their own
  swing metrics without widening any existing database column's meaning. No
  database migration, replay persistence or historical reconstruction is added.
- ABS revisions replace the matching review entry's outcome metadata; they do
  not recolor/rebuild the captured geometry. Both pitch renderers derive color
  from the revised outcome vocabulary.

Pitch timestamps name the ball position sampled, not the later wall-clock time
at which the trail is appended. `_update_pitch_trajectory` runs before that
frame's ball update, so timestamping with its `current_time` would be one source
frame wrong. `_update_ball_position` stamps `_ball_sample_ms`; every trace append
captures it. Duplicate times collapse in the snapshot, and the first labelled
endpoint ends the replayable trail. Call/banner hold frames are not flight.

Session history spans GameDay innings; filtering defaults to the current inning.
Fielding capture remains bounded by the recorder's per-play limit and the
store's 14,400-frame / eight-clip cache. Eviction removes only fielding payloads,
leaving a visible reason and all pitch/swing metadata. The most recent complete
clip is pinned. A new session, resume or session teardown clears review data;
resuming saved GameDay state does not claim to restore unsaved replay clips.

## Rendering and clocks

`ui/review_overlay.py` owns chrome, focus, comparison, history and input.
`ui/review_playback.py` is the local transport. `ui/review_views.py` adapts:

| View | Source | Clock / default |
| --- | --- | --- |
| PitchViz | Original screen samples, re-centred on the zone | Release-aligned pitch milliseconds; 0.25×; loop with a 400 ms source-time endpoint hold |
| Swing | Existing `SwingRecord` and `SwingReplayOverlay` geometry/diagnostics, then `SwingRecord.flight` and the bat's finish | Swing-window pitch milliseconds, then the ball to its first touch of the ground or the wall, or the bat to rest, whichever is later; 1/12×, easing to 1× after the frame |
| Fielding | Existing immutable frames and `fielding_renderer.draw_frame` | Original-animation milliseconds; 0.5× |

Pitch and Swing speed labels are literal fractions of real pitch time. A
0.41-second flight takes 0.41 seconds at 1× and 1.64 seconds at the 0.25× pitch
default. Swing keeps its 1/12× default for its shorter contact window. The modal
shows its opening frame before advancing playback and resets the shared clock
after that frame is displayed, excluding pre-modal time and initial renderer/font
setup from playback.

PitchViz compares the checked pitches over one release-aligned cycle: a shorter
flight holds while the longest finishes. Fielding
samples its original collision/possession boundaries and does not interpolate
through them. Swing embeds its original renderer without the old modal chrome;
its projection is re-fitted isotropically when the history sidebar changes width.
Its diagnostics (contact mark, ghost bat, spray ray) appear on the contact frame
and stay up after it. After contact the ball flies the animation's own flight
from the contact point until it first touches the ground — the landing, a
grounder's real first bounce (`ball_flight.first_bounce_distance_ft`), or the
foot of the net it struck — or the face of the outfield wall, and is held
there; a catch does not cut it short. The wall is drawn in every view from the
frame on (it fades in after it: from behind the plate it is a band across the
middle of the zone): from the side, a block where the ball meets it, which a
home run is seen to clear and a ball off the wall stops against; from above,
its foot from pole to pole; from behind the plate, solid, so a home run drops
out of sight beyond it. A ball meeting the fence is kept at least
`batted_flight.RIM_CLEARANCE_FT` to the side of the rim its verdict put it,
since it is drawn bigger than it is. A missed pitch carries on into the mitt. The bat carries on from the
frame into a finish over the lead shoulder, and the clip runs until the later of
the ball and the bat comes to rest. Each camera pulls back to hold the plate,
the ball and the finishing bat, as a function of clip time alone, so scrubbing
and playing draw the same frame.

There is **no** continuous cross-view timeline or automatic pitch-to-field cut.
Source times are explicit and never inferred from display FPS or normalized
slider percentages. The pitch model, scored closest approach, replay surface
entry and fielding presentation clock have different boundaries. Linking those
is future work, not a reason to move the bat or rerun a fielding play.

## Modal lifecycle

`ui/review_modal.run_modal` is the workspace's host. `Game.request_review` gates it to safe moments:
between pitches, completed-play screens and result screens. A live pitch or
unfinished fielding play cannot open it.

Only the review handles input. Mouse coordinates cross from the window to the
internal surface once. Resize, fullscreen and QUIT remain operational. The
underlying state's buttons are neither drawn nor sent input. Close leaves the actual
underlying state object in place—no `exit()`/`enter()` reconstruction, no menu
routing and no repeated inning/walk-off transitions.

A `finally` block compensates animation start time, ABS review deadlines,
state transition/celebration timestamps and scheduled banners. The shared clock
and held-key set are refreshed on return. Both the main loop and completed-play
loop discard the remainder of the batch that originally opened Review; otherwise
a click queued beside the review key could become Continue immediately on close.

V/R/F enter Review. `VisualizationState` remains the separate T view
(`Game.toggle_track`). `SwingView` owns its `SwingReplayOverlay` renderer and
samples it through `render_review`; there is no standalone swing modal,
duplicate renderer on `Game`, or separate input/playback loop. The geometry and
rendering tests in `tests/test_swing_replay.py` exercise that embedded path.

Transport and modal behaviour are covered against the live workspace in
`tests/test_review.py`: local deterministic seeking and layout
containment (`test_views_seek_deterministically_and_layout_contains_controls`),
timeline snap and drag clamping (`test_timeline_drag_snaps_to_original_event_and_clamps`),
the empty clip (`test_live_play_is_gated_and_empty_or_incomplete_record_is_explained`)
and the modal's wall-clock compensation
(`test_modal_restores_clocks_consumes_close_batch_and_does_not_reenter_state`).

## Verification

`tests/test_review.py` covers identity and publication timing, frozen data,
retention, ABS revisions, take/foul/empty clips, focus vs comparison, remapping,
view-state preservation, deterministic seeking, source timestamps, FPS-independent
transport, isotropic swing layout, modal return/QUIT/error handling, and event
batch isolation. Existing swing and fielding geometry/rendering tests remain in
place. Headless visual previews were also checked with the list both open and
closed; the history count and the timeline have separate layout bounds.

```bash
pytest -n0 tests/test_review.py tests/test_swing_replay.py tests/test_fielding_replay.py
pytest
ruff check .
```

Out of scope: disk/video export, audio replay, new cameras or runner paths,
reconstructing old database plays, and seamless full-play playback.
