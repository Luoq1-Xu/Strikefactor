# ⚾ StrikeFactor

A pygame baseball batting simulator that puts you in the batter's box against elite MLB pitchers. Easy to start up and quickly jump into the action. Face off against AI-controlled pitchers with Statcast-style 3D pitch physics, continuous contact quality scoring, and precise timing mechanics.

## 🎮 Getting Started

### Setup
StrikeFactor uses [uv](https://docs.astral.sh/uv/) to manage Python and its
dependencies. Install uv once (`curl -LsSf https://astral.sh/uv/install.sh | sh`
or `brew install uv`), then from the repository root:

```bash
uv run strikefactor
```

That's all you need. The first run installs Python 3.12 if necessary, creates `.venv`, and
installs the exact versions pinned in `uv.lock`. Later runs start immediately.
Use `uv sync` to update the environment after pulling changes.

Without uv: `pip install -e .` then `python -m strikefactor` (Python 3.12+).
`python strikefactor/main.py` does not work: `strikefactor` is a package and
must be launched as one.

### Where your data lives
Settings, key bindings, the pitchers' trained AIs, the pitch database and your
stats and GameDay history are kept in a per-user data directory, never in the
repository:

- macOS: `~/Library/Application Support/StrikeFactor`
- Windows: `%APPDATA%\StrikeFactor`
- Linux: `$XDG_DATA_HOME/strikefactor` (usually `~/.local/share/strikefactor`)

Set `STRIKEFACTOR_DATA_DIR` to keep it somewhere else. The game prints the
directory it is using at startup. Data saved by older versions inside
`strikefactor/` is copied over automatically the first time you launch; the
originals are left where they were.

### How to Play
1. **Choose your mode** - Select Arcade, GameDay or Sandbox from the main menu
2. **Choose your opponent and ballpark** - Left/Right turn through the pitchers, Up/Down through the parks
3. **Watch the pitch** - Follow the ball as it flies toward home plate
4. **Time your swing** - Move your mouse cursor to where you think the ball will be
5. **Make contact** - Press **W** for a contact swing or **E** for a power swing at just the right moment

The key is timing and positioning - swing too early or too late, and you'll miss. Power swings have a smaller contact window (requiring more precise timing) but yield better hit outcomes. Contact swings are easier to connect but produce weaker results.

Contact quality is scored on a continuous 0.0–1.0 scale using timing accuracy and vertical bat-ball alignment (combined via geometric mean), so both dimensions matter equally.

## 🎯 Game Modes

### Arcade Mode
Face a single inning of continuous at-bats against your selected pitcher, or start a Random Scenario from the same screen. Settings and key bindings are on the main menu.

### GameDay Mode
Full 9-inning baseball simulation featuring:
- Play at home and bat last, or away and bat first, where the opponent can walk it off
- Simulated opponent at-bats with a 9-batter lineup, in the same ballpark as yours, who ground into double plays about as often as you do
- Starting pitcher with reliever substitutions based on pitch count, innings pitched, and runs allowed
- Pitcher fatigue system that increases hit probability from pitch 50 onward
- Momentum bonuses for consecutive hits (up to +8%)
- Clutch bonuses with runners in scoring position (+3%)
- Retro-styled inning-by-inning box score panel
- Career win/loss record saved across sessions

### Series
A best-of-five against one club, from GameDay's SERIES button:
- Three clubs, each with its own park, three-man rotation and bullpen, and each a better-hitting side than the last
- Games 1, 2 and 5 are in your park and games 3 and 4 in theirs
- You choose your starter for every game. Pitchers on both sides carry tiredness from one game into the next: tired arms are pulled sooner, yours give up more hits and theirs are slower and easier to time
- Leave at any point and pick it up again from the same button. Starting a new series forfeits the one in progress
- Every game counts in your GameDay record, and series won and lost are kept for each club

### Sandbox Mode
Practice mode for honing your skills against specific pitches:
- Endless play with unlimited outs; runners use normal advances and tag-ups throughout
- Manually select which pitch type to face via on-screen buttons
- Press **Q** to trigger each pitch on demand
- Live triple slash line (BA/OBP/SLG) displayed in the scoreboard
- Great for learning pitch movement and practicing timing

### Random Scenario Mode
You come up in the bottom of the ninth against a random pitcher, needing one or two runs to win:
- The bases, outs and count are already set, from a leadoff at-bat to bases loaded with two down
- The winning run ends it as a walk-off; the third out loses it
- Wins in a row build a streak, kept separately for each difficulty
- Leaving a scenario after its first pitch counts as a loss

## 🏟️ Ballparks

The outfield wall decides home runs, balls off the wall and how far a fielder can go back, so each park plays differently:

| Park | Left | Centre | Right | What stands out |
|---|---|---|---|---|
| Neutral Park | 360 | 400 | 360 | Symmetrical, with a 12 ft fence all the way round |
| Fenway Park | 310 | 390 | 302 | The 37 ft Green Monster in left, a 420 ft triangle, a low rail in right |
| Yankee Stadium | 318 | 408 | 314 | A short porch in right |
| Dodger Stadium | 330 | 395 | 330 | Symmetrical, with a 4 ft rail in each corner |
| Oracle Park | 339 | 391 | 309 | A 24 ft wall in right and 415 ft in Triples Alley |
| Daikin Park | 315 | 409 | 326 | The Crawford Boxes, close behind a 19 ft wall in left |

The real parks are shorter down the lines than the neutral one and give up more home runs. The park you pick is kept for every mode until you change it; a GameDay game finishes in the park it started in. In GameDay the park affects the opponent's hitting too.

## ⚾ Pitchers

Seven elite pitchers, each with unique pitch arsenals and AI behavior:

| Pitcher | Hand | Pitches |
|---------|------|---------|
| **Chris Sale** | L | Four-Seam Fastball (95), Slider (79), Sinker (94), Changeup (87) |
| **Jacob deGrom** | R | Fastball (99), Slider (91), Changeup (89), Curveball (81) |
| **Roki Sasaki** | R | Fastball (96), Splitter (85) |
| **Yoshinobu Yamamoto** | R | Fastball (96), Splitter (89), Curveball (73) |
| **Shane McClanahan** | L | Fastball (97), Slider (83), Changeup (87), Curveball (78) |
| **Jacob Misiorowski** | R | Fastball (101), Cutter (96), Slider (92), Curveball (88) |
| **Aaron Ashby** | L | Sinker (98), Curveball (84), Slider (85), Changeup (92) |

Each pitcher except Misiorowski and Ashby has a pre-trained Q-learning AI model (theirs start fresh and learn as you play) that adapts pitch selection based on the game situation. Pitchers also use an intent-based targeting system that classifies count state (first pitch, ahead, behind, even, full) and adjusts zone/edge/chase/ball probabilities accordingly, with per-pitch-type biases (e.g., fastballs target the zone more, sliders target the chase zone).

## 🎮 Controls

| Key | Action |
|-----|--------|
| **W** | Contact Swing |
| **E** | Power Swing |
| **S** | Preview a check swing during flight (Sandbox only, scored as a take) |
| **Q** | Trigger Pitch (Sandbox mode) |
| **SPACE** | Quick Pitch |
| **H** | Toggle UI |
| **Z** | Cycle Strikezone Modes |
| **M** | Toggle Umpire Sound |
| **B** | Toggle Batter Visibility |
| **V** | Review — PitchViz history and trajectory comparison |
| **T** | Review — gameplay-camera pitch flight |
| **R** | Review — latest swing, side/overhead/umpire analysis, then the follow-through and the ball off the bat |
| **F** | Review — latest recorded ball/fielding play |
| **G** | Send the highlighted runner one more base (Manual baserunning) |
| **D** | Retreat the highlighted runner or cancel a queued advance |
| **TAB** | Select the next runner (Manual baserunning) |
| **ESC** | Return to Main Menu |

All key bindings (except swing controls) can be customized in the settings menu.
Play is keyboard-driven: there are no on-screen buttons during an at-bat, apart
from Sandbox's pitcher and pitch selectors.

**Unified Review:** use V/T/R/F to enter the same workspace
at a specific view. It is available between pitches, on completed-play screens,
and from inning/game results. Escape closes it without advancing the game.

- Click a history **row** to focus a pitch; use its **checkbox** to include it
  in PitchViz/Pitch Flight comparisons. Type and inning/session filters affect
  the list; Select Filtered adds those pitches, while Clear clears all comparisons.
- V/T/R/F switch views without changing the focused pitch. Outside Review,
  R/F find the latest eligible swing/play—even after a subsequent take or miss.
  A missing swing or recording is explained rather than replaced by another pitch.
- Space plays/pauses or restarts at the end; Left/Right scrub; Home/End seek;
  Up/Down select pitches. Use the timeline and event buttons to inspect contact,
  catches, misplays, wall impacts and throws. Hide History for a larger view.
- Tab or the camera button cycles Swing's side, overhead and umpire (from
  behind the plate, as you face the pitch) views. Swing holds for a second on
  the contact frame (on a miss, the frame the miss is read on), then plays on
  with the speed easing up to 1×: the bat follows through to its finish, and a
  ball in play or a foul is followed off the bat until it first touches the
  ground — the landing, a grounder's first bounce, or the foot of the net —
  or strikes the outfield wall, whether or not it was caught, with each camera
  pulling back to keep it in view. The wall is drawn in all three views once
  the ball is away: a home run is seen clearing it (from behind the plate it
  drops out of sight beyond it), and a ball off the wall stops against its
  face. A missed pitch carries on into the mitt. Space during the hold
  stops there; the CONTACT (or MISS) event jumps back to it. PitchViz and
  Pitch Flight default to 0.25×; Swing defaults to 1/12×. In these views, 1× is
  real pitch time: a 0.41-second pitch takes 1.64 seconds at 0.25×.
  Fielding defaults to 0.5× the **original animation**.
  1/2/3 select the displayed speeds. Loop and Restart are available in every view.
- History is session-local, including earlier GameDay innings. Fielding clips
  use a bounded cache (up to eight clips / 14,400 captured frames); the latest
  complete clip is retained. Expired clips keep their pitch metadata. No saved
  replay or audio playback is included.

See [docs/unified-review.md](docs/unified-review.md) for the data and playback contracts.

## ⚙️ Settings

### Difficulty Levels
| Level | Timing Window | Contact Zone | Out Probability |
|-------|---------------|--------------|-----------------|
| Rookie | +50% | +40% | Reduced |
| Amateur | Baseline | Baseline | Baseline |
| Professional | -20% | -10% | +20% |
| All-Star | -40% | -20% | +40% |
| Hall of Fame | -60% | -30% | +60% |

### Display Options
- **Display FPS**: 60 or 120 Hz
- **Engine FPS**: 60 or 120 Hz (affects physics calculations)
- **Display Mode**: Windowed or Fullscreen

### Audio Settings
- Master volume control
- Umpire calls toggle

### Gameplay Options
- Strikezone visibility toggle
- **Pitch Location**: On (default) or Off. Off removes the ring that marks where
  the pitch crossed the plate, so the ball leaves no trace once it arrives and
  only an ABS challenge reveals where it was.
- Batter handedness (Right/Left)
- **Baserunning**: Auto (default) or Manual. In Manual, runners take at most one
  automatic base; every further base needs **G**. The field shows the current
  destination and the exact next base a Send will add. Press **D** to return a
  moving runner to their last touched base, or cancel a queued advance while
  keeping a required leg. Controls remain available during running and for
  **2.5 seconds after runners and the ball settle**. Use **Tab** to select a
  different runner. You can send runners while liners, flies and popups are
  airborne. If caught, **NEEDS TAG AT** marks runners who left early; press
  **D** to return through the required bags. The defense can appeal at the
  original bag even after the runner reaches another base or crosses home.
  Forced runners must reach their required base. The
  **D HOLD** prompt confirms a settled play without waiting for the timer. The
  defense can redirect unreleased throws and make a play at the return base.
  All three running keys are remappable. Use Up/Down or the mouse wheel to scroll settings
  and key bindings.

## 📊 Analytics & Visualization

### Strikezone Display Modes
Cycle through 5 modes with the **Z** key:
1. Hidden
2. Outline only
3. 9-segment grid overlay
4. Heatmap by hit count
5. Heatmap with batting averages

### PitchViz Mode
Visual replay and analysis of thrown pitches:
- Frame-by-frame trajectory animation
- Pitch location visualization on strikezone grid
- Real-time pitch velocity display
- Color-coded outcome indicators (strikes, balls, hits, outs)

### Pitch Database
Every pitch is recorded to a SQLite database (`strikefactor.db`) with:
- Full 9-parameter kinematics (position, velocity, acceleration)
- 20-point sampled trajectory for each pitch
- At-bat context (count, outs, runners, batter handedness, previous pitch)
- Swing data (type, timing, outcome)
- Derived metrics (speed, horizontal/vertical break, plate location)
- Session tracking with timestamps for longitudinal analysis

### Statistics Tracking
- Hit location heatmap (9-segment strikezone breakdown)
- Batting average by zone
- Career statistics saved to `batting_stats.json` in your data directory (cumulative all-time stats)
- Triple slash line (BA/OBP/SLG) and OPS
- In-game stats: hits, walks, strikeouts, runs

## ⚾ Pitch Physics

### Statcast-Style 3D Simulation
Pitches are modeled using MLB Statcast's 9-parameter constant-acceleration kinematic model:
- Full 3D trajectory tracking: x (horizontal), y (toward pitcher), z (vertical)
- Realistic air drag deceleration (~30 ft/s²)
- Magnus force acceleration for spin-induced pitch movement (break)
- Umpire camera projection converts 3D world coordinates to 2D screen view
- Each pitcher has a 3D release position computed from their sprite and camera geometry

### Contact Quality Gradient
Hit outcomes use a continuous quality score (0.0–1.0) based on:
- **Timing accuracy**: Gaussian falloff centered on perfect contact (σ ~35ms)
- **Vertical alignment**: Gaussian falloff centered on perfect bat-ball alignment (σ ~25px)
- Combined via geometric mean so both timing and position matter equally
- Higher quality reduces out probability and increases extra-base hit chance
- Separate outcome tables for contact swings (more singles) vs power swings (more XBH)

### Pitcher Fatigue
- Fatigue builds from pitch 50 onward (0.0–1.0 scale)
- Velocity penalty: up to -5% at max fatigue
- Movement penalty: up to -10% at max fatigue
- Mistake pitch chance: increases with fatigue (up to 15% at 100+ pitches)
- Fatigue labels: Fresh → Low → Moderate → High → Gassed

## 🤖 AI System

### Pitcher AI
Q-learning based pitch selection that considers:
- Current count (balls-strikes)
- Outs and runner positioning
- Previous pitch history
- Adaptive learning from player behavior
- Zone/chase pitch targeting for advanced pitchers (e.g., deGrom)

### Intent-Based Pitch Targeting
Count-aware pitch location system layered on top of Q-learning:
- Count state classification: `first_pitch`, `ahead`, `behind`, `even`, `full`
- Intent probability table determines zone vs. edge vs. chase vs. ball targeting
- Per-pitch-type biases (fastballs favor zone, sliders favor chase, changeups favor edge)
- Command error based on pitcher's individual command rating

### Umpire AI
Pre-trained ML model for consistent ball/strike calls based on pitch location.

## 🎯 Hit Outcomes

Possible results based on timing, swing type, and contact location:
- **Strikeout** (called or swinging)
- **Walk** (4 balls)
- **Single**, **Double**, **Triple**, **Home Run**
- **Foul Ball**
- **Flyout**, **Groundout**, **Lineout**
- **Fielder's Choice** when the defense plays on a preceding runner
- **Double Play**, including 6–4–3, 4–6–3, and 5–4–3 ground-ball turns

With a runner on first, the defense compares taking the out at first with
forcing the runner at second and relaying to first. Coverage, transfers,
throw speed, bobbles, and actual runner arrivals determine each out. Beating
the relay produces a fielder's choice with no hit credited. Auto and Manual
use the same defense and force rules; Fielding Review records both putouts.

Power swings increase extra-base hit potential but require more precise timing. Contact swings are more forgiving but produce weaker outcomes.

## 🔧 Requirements

- Python 3.12+ (uv installs it for you)
- Runtime: pygame-ce, numpy, pandas, matplotlib, scikit-learn, rich.
  They are declared in `pyproject.toml` and locked in `uv.lock`.

For development, `uv sync` also installs the dev tools (pytest, pytest-xdist, ruff):

```bash
uv run pytest            # fast tests (a few seconds)
uv run pytest -m ""      # everything, including the slow simulation tests
uv run ruff check .      # lint
uv run python pitch_analysis.py   # offline pitch analysis figures + report
```

Have fun!
