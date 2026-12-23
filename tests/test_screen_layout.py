"""Every screen's buttons, read from the screen itself.

A state lists the buttons it has right now (`buttons()`), so layout can be
checked for every phase and sub-mode without rendering a frame or building a
`Game`. Two buttons that overlap are not just untidy: the first one listed
takes the click, which is how PITCHVIZ (an Arcade sidebar slot) once ate the
SASAKI pitcher switch in Sandbox.
"""

from types import SimpleNamespace

import pygame
import pytest

from strikefactor.gameplay import game_states as gs
from strikefactor.gameplay.series import Series
from strikefactor.gameplay.series_state import SeriesState
from strikefactor.gameplay.stats_state import StatsState
from strikefactor.settings_manager import SettingsManager
from strikefactor.ui import gameday_theme as gdt
from strikefactor.ui.pitcher_select import CARD_RECT, PitcherSelect
from strikefactor.ui.settings_panel import KeyBindingsPanel, SettingsPanel
from strikefactor.utils.pitch_physics import DEFAULT_CAMERA

SCREEN_RECT = pygame.Rect(0, 0, gdt.SCREEN_W, gdt.SCREEN_H)


def _game():
    return SimpleNamespace(
        pitcher_manager=None,
        settings_manager=SettingsManager(),
        banner=SimpleNamespace(hide_banner=lambda: None))


def _gameday_setup(resume):
    state = gs.GameDayState(_game())
    state._has_resume = resume
    return state


def _transition(phase):
    game = _game()
    game.gameday_manager = SimpleNamespace(is_top_inning=False, series_game=None)
    state = gs.GameDayTransitionState(game)
    state.phase = phase
    return state


class _Pitcher:
    def __init__(self, pitches):
        self._pitches = list(pitches)

    def get_pitch_names(self):
        return list(self._pitches)


_ROSTER = ('sale', 'degrom', 'yamamoto', 'sasaki', 'mcclanahan', 'misiorowski', 'ashby')


def _sandbox(pitches=('FF', 'SL', 'CH', 'SI'), ui_visible=True):
    """A Sandbox state on a stub game whose seven pitchers share an arsenal."""
    game = _game()
    pitchers = {name: _Pitcher(pitches) for name in _ROSTER}

    def set_current_pitcher(name):
        game.current_pitcher = pitchers[name]

    game.pitcher_manager = SimpleNamespace(
        pitchers=pitchers, set_current_pitcher=set_current_pitcher)
    game.current_pitcher = pitchers['sale']
    game.key_binding_manager = SimpleNamespace(is_ui_visible=lambda: ui_visible)
    state = gs.SandboxGameplayState(game)
    state.active_pitches = set(pitches)
    return state


def _inning_end(revealed=True):
    game = _game()
    game.continued = 0

    def continue_to_summary():
        game.continued += 1

    game.continue_to_summary = continue_to_summary
    state = gs.InningEndState(game)
    state._continue_revealed = revealed
    return state


def _stats(tab=0):
    state = StatsState(_game())
    state.tab = tab
    return state


def _list(cls, pages=3, page=1, selected=None):
    state = cls(_game())
    state.items = [object()] * (cls.PAGE_SIZE * pages)
    state.page = page
    state.selected = selected
    return state


def _series(picking=False, finished=0, current=None):
    state = SeriesState(_game())
    state.picking = picking
    if finished or not picking:
        state.series = Series('s', 'nightcaps', 'neutral', 'amateur', '',
                              games=[{'player_score': 2, 'opponent_score': 1}] * finished,
                              current=current)
    return state


# Every screen and phase that shows buttons: label -> the buttons it shows.
SCREENS = {
    'mode_select': lambda: gs.ModeSelectState(_game()).buttons(),
    'arcade_menu': lambda: gs.MenuState(_game()).buttons(),
    'sandbox_menu': lambda: gs.SandboxMenuState(_game()).buttons(),
    'summary': lambda: gs.SummaryState(_game()).buttons(),
    'settings': lambda: SettingsPanel().footer_buttons(),
    'key_bindings': lambda: KeyBindingsPanel().footer_buttons(),
    'gameday_setup': lambda: _gameday_setup(False).buttons(),
    'gameday_setup_with_resume': lambda: _gameday_setup(True).buttons(),
    'gameday_leadoff': lambda: _transition("LEADOFF").buttons(),
    'gameday_between_innings': lambda: _transition("SHOW_SCORE").buttons(),
    'gameday_opponent_half': lambda: _transition("SIMULATING").buttons(),
    'gameday_final': lambda: _transition("FINAL").buttons(),
    'gameday_resume_list': lambda: _list(gs.GameDayResumeState).buttons(),
    'gameday_history_list': lambda: _list(gs.GameDayHistoryState).buttons(),
    'gameday_history_detail':
        lambda: _list(gs.GameDayHistoryState, selected={'date': ''}).buttons(),
    'inning_end': lambda: _inning_end().buttons(),
    'sandbox_gameplay': lambda: _sandbox().buttons(),
    'sandbox_gameplay_seven_pitches':
        lambda: _sandbox(('FF', 'SI', 'FC', 'SL', 'CU', 'CH', 'FS')).buttons(),
    'stats_you': lambda: _stats().buttons(),
    'stats_pitcher': lambda: _stats(tab=1).buttons(),
    'series_pick': lambda: _series(picking=True).buttons(),
    'series_between_games': lambda: _series(finished=1).buttons(),
    'series_game_waiting': lambda: _series(current={}).buttons(),
    'series_over': lambda: _series(finished=3).buttons(),
}

# Screens whose buttons sit over the field rather than on a menu page. They
# are laid out against the play, not the page margins, and leaving is a key.
_IN_GAME = {'inning_end', 'sandbox_gameplay', 'sandbox_gameplay_seven_pitches'}


@pytest.mark.parametrize('screen', SCREENS)
def test_no_two_buttons_overlap(screen):
    buttons = SCREENS[screen]()
    clashes = [(a.action, b.action) for i, a in enumerate(buttons)
               for b in buttons[i + 1:] if a.rect.colliderect(b.rect)]
    assert not clashes, f"overlapping buttons on '{screen}': {clashes}"


@pytest.mark.parametrize('screen', SCREENS)
def test_every_button_is_on_screen(screen):
    for button in SCREENS[screen]():
        assert SCREEN_RECT.contains(button.rect), button


@pytest.mark.parametrize('screen', sorted(set(SCREENS) - _IN_GAME))
def test_menu_buttons_stay_inside_the_page_margins(screen):
    for button in SCREENS[screen]():
        assert button.rect.left >= gdt.MARGIN_X, button
        assert button.rect.right <= gdt.SCREEN_W - gdt.MARGIN_X, button


@pytest.mark.parametrize('screen', SCREENS)
def test_action_ids_are_unique_on_a_screen(screen):
    """The group reports *which action* fired; two buttons sharing an id
    would be indistinguishable to the state."""
    actions = [b.action for b in SCREENS[screen]()]
    assert len(actions) == len(set(actions))


# BACK (or MAIN MENU, where backing out abandons a game) is the same slot on
# every screen that has one.
_BACK_ACTIONS = {'back', 'back_to_main', 'back_from_keybinds', 'gd_list_back',
                 'gameday_main_menu', 'back_to_main_menu'}
# The main menu is the root, and a finished game has nothing to back out of.
_NO_WAY_BACK = {'mode_select', 'gameday_final'}


@pytest.mark.parametrize('screen', sorted(set(SCREENS) - _IN_GAME))
def test_the_way_back_is_always_in_the_same_place(screen):
    backs = [b for b in SCREENS[screen]() if b.action in _BACK_ACTIONS]
    for button in backs:
        assert button.rect == gdt.footer_back_rect()
    assert len(backs) == (0 if screen in _NO_WAY_BACK else 1)


# ── What each menu's buttons do ──────────────────────────────────────────

class _RecordingGame:
    """A stand-in `Game`: any method a screen calls is recorded, not run."""

    menu_state = 0

    def __init__(self):
        self.calls = []
        self.pitcher_manager = None
        self.settings_manager = SettingsManager()
        self.banner = _game().banner

    def __getattr__(self, name):
        def method(*args):
            self.calls.append((name, *args))
        return method


def _press(state, action):
    """Click the button with ``action`` on ``state``."""
    rect = {b.action: b.rect for b in state.buttons()}[action]
    state.handle_event(pygame.event.Event(
        pygame.MOUSEBUTTONDOWN, button=1, pos=rect.center))


def test_the_main_menu_offers_the_three_modes_stats_and_settings():
    actions = [b.action for b in gs.ModeSelectState(_game()).buttons()]
    assert actions == ['arcade_mode', 'gameday', 'sandbox_mode', 'stats',
                       'settings']


def test_every_main_menu_action_maps_to_a_game_method():
    from strikefactor.main import Game

    actions = {b.action for b in gs.ModeSelectState(_game()).buttons()}
    assert actions == set(gs.ModeSelectState._ACTIONS)
    for method in gs.ModeSelectState._ACTIONS.values():
        assert callable(getattr(Game, method, None)), method


@pytest.mark.parametrize('action,method', gs.ModeSelectState._ACTIONS.items())
def test_each_main_menu_button_opens_its_screen(action, method):
    game = _RecordingGame()
    _press(gs.ModeSelectState(game), action)
    assert game.calls == [(method,)]


def test_the_main_menu_is_fully_reachable_from_the_keyboard():
    """The cursor starts on the first mode, so ENTER has a visible target
    before any key is pressed, and the arrows reach SETTINGS."""
    game = _RecordingGame()
    state = gs.ModeSelectState(game)
    state.enter()
    state.handle_event(_key(pygame.K_RETURN))
    assert game.calls == [('enter_arcade_mode',)]

    game.calls.clear()
    state.enter()
    for _ in range(4):
        state.handle_event(_key(pygame.K_DOWN))
    state.handle_event(_key(pygame.K_RETURN))
    assert game.calls == [('enter_settings_menu',)]


@pytest.mark.parametrize('how', ['back', pygame.K_ESCAPE])
def test_stats_goes_back_to_the_main_menu_without_a_teardown(how):
    """STATS only reads, so leaving it must not run the session teardown
    (`return_to_mode_select`), which saves every pitcher's AI."""
    game = _RecordingGame()
    state = StatsState(game)
    if how == 'back':
        _press(state, how)
    else:
        state.handle_event(_key(how))
    assert game.calls == [('exit_stats',)]


def test_stats_tabs_and_difficulty_chips_select_on_click():
    game = _RecordingGame()
    state = StatsState(game)
    _press(state, ('tab', 3))
    assert state.tab == 3
    _press(state, ('difficulty', 'amateur'))
    assert state.difficulty == 'amateur'
    selected = {b.action for b in state.buttons() if b.selected}
    assert selected == {('tab', 3), ('difficulty', 'amateur')}
    assert game.calls == []


def test_stats_left_and_right_walk_the_tabs_and_wrap():
    state = StatsState(_RecordingGame())
    state.handle_event(_key(pygame.K_LEFT))
    assert state.tab == len(StatsState.TAB_LABELS) - 1
    state.handle_event(_key(pygame.K_RIGHT))
    state.handle_event(_key(pygame.K_RIGHT))
    assert state.tab == 1


def test_gameday_is_a_mode_not_a_button_on_the_arcade_menu():
    assert 'gameday' in {b.action for b in gs.ModeSelectState(_game()).buttons()}
    assert 'gameday' not in {b.action for b in gs.MenuState(_game()).buttons()}


def test_every_pitcher_on_the_carousel_has_an_arcade_mode_name():
    from strikefactor.gameplay.gameday_manager import ALL_PITCHERS
    assert set(ALL_PITCHERS) == set(gs.MenuState.ARCADE_MODE_NAMES)


def test_the_arcade_menu_starts_an_inning_against_the_chosen_pitcher():
    game = _RecordingGame()
    state = gs.MenuState(game)
    state.handle_event(_key(pygame.K_RIGHT))
    pitcher = state.select.selected()
    state.handle_event(_key(pygame.K_RETURN))
    assert game.calls == [
        ('enter_gamemode', gs.MenuState.ARCADE_MODE_NAMES[pitcher], pitcher)]


@pytest.mark.parametrize('action,call', [
    ('random_scenario', ('enter_random_scenario',)),
    ('back', ('return_to_mode_select',)),
])
def test_the_arcade_menu_s_other_buttons(action, call):
    game = _RecordingGame()
    _press(gs.MenuState(game), action)
    assert game.calls == [call]


def test_the_sandbox_menu_starts_with_the_chosen_pitcher_or_backs_out():
    game = _RecordingGame()
    state = gs.SandboxMenuState(game)
    _press(state, 'confirm')
    assert game.calls == [('_enter_sandbox_gameplay', state.select.selected())]

    game.calls.clear()
    state.handle_event(_key(pygame.K_ESCAPE))
    assert game.calls == [('return_to_mode_select',)]


@pytest.mark.parametrize('event_or_action,call', [
    ('play_again', ('set_menu_state', 0)),
    (pygame.K_RETURN, ('set_menu_state', 0)),
    ('back_to_main_menu', ('return_to_mode_select',)),
    (pygame.K_ESCAPE, ('return_to_mode_select',)),
])
def test_the_summary_plays_again_or_returns_to_the_main_menu(event_or_action, call):
    game = _RecordingGame()
    state = gs.SummaryState(game)
    if isinstance(event_or_action, str):
        _press(state, event_or_action)
    else:
        state.handle_event(_key(event_or_action))
    assert game.calls == [call]


def test_the_summary_reads_the_inning_before_the_scorekeeper_is_reset():
    """`enter` resets the scorekeeper, so the screen has to have taken its
    numbers first; it cannot read them live while it draws."""
    score = [4]
    game = SimpleNamespace(
        scoreKeeper=SimpleNamespace(get_score=lambda: score[0]),
        hits=3, currentwalks=1, currentstrikeouts=2,
        field_renderer=SimpleNamespace(
            get_triple_slash_line=lambda: ".300/.400/.500"),
        current_pitcher=SimpleNamespace(name="Chris Sale"))
    state = gs.SummaryState(game)
    state._collect_summary()
    score[0] = 0                                    # the reset
    assert state.runs == 4
    assert dict(state.cells) == {"HITS": "3", "WALKS": "1", "STRIKEOUTS": "2"}
    assert state.batting_line == ".300/.400/.500"
    assert state.pitcher_name == "Chris Sale"


def test_gameday_s_exits_lead_to_the_main_menu_and_its_own_setup():
    """GameDay hangs off the main menu now, so nothing in it may drop the
    player on the Arcade pitcher pick."""
    game = _RecordingGame()
    _press(gs.GameDayState(game), 'back')
    assert game.calls == [('return_to_mode_select',)]

    game = _RecordingGame()
    game.gameday_manager = SimpleNamespace(is_top_inning=False)
    _press(_transition_on(game, "SHOW_SCORE"), 'gameday_main_menu')
    assert game.calls == [('return_to_mode_select',)]

    game = _RecordingGame()
    game.current_pitcher = SimpleNamespace(clear_fatigue_stats=lambda: None)
    game.gameday_manager = SimpleNamespace(series_game=None)
    _press(_transition_on(game, "FINAL"), 'final_menu')
    assert game.calls == [('leave_gameday_game',)]
    _press(gs.GameDayState(game), 'gameday_series')
    assert game.calls[-1] == ('enter_series',)


def _transition_on(game, phase):
    state = gs.GameDayTransitionState(game)
    state.phase = phase
    return state


# ── Pitcher select ───────────────────────────────────────────────────────

def _select(extras=None):
    return PitcherSelect(None, SettingsManager(), header="=== TEST ===", subtitle="",
                         extras=extras)


def _key(code):
    return pygame.event.Event(pygame.KEYDOWN, key=code, mod=0)


def test_the_arrows_flank_the_card_and_the_confirm_sits_under_it():
    buttons = {b.action: b.rect for b in _select().buttons()}
    assert buttons['prev'].right < CARD_RECT.left
    assert buttons['next'].left > CARD_RECT.right
    assert buttons['prev'].centery == buttons['next'].centery == CARD_RECT.centery
    assert buttons['confirm'].centerx == CARD_RECT.centerx == gdt.SCREEN_W // 2
    assert buttons['confirm'].top > CARD_RECT.bottom


@pytest.mark.parametrize('count', [1, 2, 3])
def test_extra_buttons_share_the_width_of_the_confirm_button(count):
    extras = [(f'extra{i}', f"EXTRA {i}") for i in range(count)]
    buttons = {b.action: b.rect for b in _select(lambda: extras).buttons()}
    row = [buttons[action] for action, _label in extras]
    assert row[0].left == buttons['confirm'].left
    assert row[-1].right == buttons['confirm'].right
    assert all(r.top > buttons['confirm'].bottom for r in row)
    assert not any(a.colliderect(b) for i, a in enumerate(row)
                   for b in row[i + 1:])


def test_left_and_right_turn_the_carousel_and_report_nothing():
    select = _select()
    start = select.selected()
    assert select.handle_event(_key(pygame.K_RIGHT)) is None
    assert select.selected() != start
    assert select.handle_event(_key(pygame.K_LEFT)) is None
    assert select.selected() == start


def test_the_arrow_buttons_turn_the_carousel_too():
    select = _select()
    start = select.selected()
    rects = {b.action: b.rect for b in select.buttons()}
    click = pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1,
                               pos=rects['next'].center)
    assert select.handle_event(click) is None
    assert select.selected() != start


def test_up_and_down_and_their_buttons_step_the_ballpark():
    """It is a setting, so it is still where it was left on every other pick
    screen, and nothing is reported to the state."""
    select = _select()
    parks = SettingsManager.BALLPARKS
    assert select.ballpark.park().key == parks[0]
    assert select.handle_event(_key(pygame.K_DOWN)) is None
    assert select.ballpark.park().key == parks[1]
    assert select.handle_event(_key(pygame.K_UP)) is None
    assert select.handle_event(_key(pygame.K_UP)) is None
    assert select.ballpark.park().key == parks[-1], "it wraps"
    rects = {b.action: b.rect for b in select.buttons()}
    for action, expected in (('park_next', parks[0]), ('park_prev', parks[-1])):
        click = pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1,
                                   pos=rects[action].center)
        assert select.handle_event(click) is None
        assert select.ballpark.park().key == expected
    assert SettingsManager().get_ballpark() == parks[-1], "saved"
    select.ballpark.settings.set_setting('ballpark', parks[0])


@pytest.mark.parametrize('show_side', [False, True])
def test_every_ballpark_is_drawn_inside_its_column(show_side):
    """Nothing of any park's outline, name or distances runs over the edge of
    the page or into the card's arrow."""
    from strikefactor.ui import ballpark_picker
    select = PitcherSelect(None, SettingsManager(), header="=== TEST ===",
                           subtitle="", show_side=show_side)
    fonts = gdt.load_fonts()
    for key in SettingsManager.BALLPARKS:
        select.ballpark.settings.set_setting('ballpark', key)
        surface = pygame.Surface((gdt.SCREEN_W, gdt.SCREEN_H), pygame.SRCALPHA)
        select.ballpark.render(surface, fonts)
        drawn = surface.get_bounding_rect()
        assert ballpark_picker.RECT.contains(drawn), (key, drawn)
        up, down, *sides = (b.rect for b in select.ballpark.buttons())
        floor = min([down.top] + [side.top for side in sides])
        assert drawn.top > up.bottom and drawn.bottom < floor, (key, drawn)
    select.ballpark.settings.set_setting('ballpark', 'neutral')


def test_enter_confirms_and_escape_backs_out():
    select = _select()
    assert select.handle_event(_key(pygame.K_RETURN)) == 'confirm'
    assert select.handle_event(_key(pygame.K_ESCAPE)) == 'back'


def test_every_button_reports_its_own_action():
    extras = [('gameday_resume', "RESUME"), ('gameday_past_games', "PAST GAMES")]
    select = _select(lambda: extras)
    for button in select.buttons():
        if button.action in ('prev', 'next', 'park_prev', 'park_next'):
            continue
        click = pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1,
                                   pos=button.rect.center)
        assert select.handle_event(click) == button.action


# ── GameDay ──────────────────────────────────────────────────────────────

def test_resume_is_offered_only_when_a_game_is_waiting():
    without = {b.action for b in _gameday_setup(False).buttons()}
    with_resume = {b.action for b in _gameday_setup(True).buttons()}
    assert 'gameday_resume' not in without
    assert with_resume - without == {'gameday_resume'}
    assert 'gameday_past_games' in without


@pytest.mark.parametrize('phase,primary', [
    ("LEADOFF", 'start_batting'),
    ("SHOW_SCORE", 'next_inning'),
    ("SIMULATING", 'start_batting'),
    ("FINAL", 'final_menu'),
])
def test_each_phase_has_one_primary_button_and_the_game_log(phase, primary):
    buttons = _transition(phase).buttons()
    assert [b.action for b in buttons if b.style == 'primary'] == [primary]
    assert 'view_game_log' in {b.action for b in buttons}


def test_home_or_away_is_chosen_under_the_park_in_gameday_only():
    select = PitcherSelect(None, SettingsManager(), header="=== TEST ===",
                           subtitle="", show_side=True)

    def sides():
        return {b.action: b for b in select.buttons()
                if b.action.startswith('side_')}

    assert [b.selected for b in sides().values()] == [True, False], "home first"
    for side in ('away', 'home'):
        click = pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1,
                                   pos=sides()[f'side_{side}'].rect.center)
        assert select.handle_event(click) is None, "the screen's own button"
        assert SettingsManager().get_gameday_side() == side, "saved"
        assert [a for a, b in sides().items() if b.selected] == [f'side_{side}']
    assert not [b for b in _select().buttons() if b.action.startswith('side_')]
    assert [b for b in _gameday_setup(False).buttons()
            if b.action.startswith('side_')]


def test_a_finished_game_offers_no_way_to_abandon_it():
    assert 'gameday_main_menu' not in {
        b.action for b in _transition("FINAL").buttons()}


def test_every_transition_button_has_a_handler():
    seen = set()
    for phase in gs.GameDayTransitionState._PRIMARY:
        seen |= {b.action for b in _transition(phase).buttons()}
    assert seen == set(gs.GameDayTransitionState._BUTTON_ACTIONS)
    for method in gs.GameDayTransitionState._BUTTON_ACTIONS.values():
        assert callable(getattr(gs.GameDayTransitionState, method, None)), method


def test_enter_fires_the_primary_button_of_the_phase(monkeypatch):
    state = _transition("SIMULATING")
    fired = []
    monkeypatch.setattr(state, '_start_player_batting',
                        lambda: fired.append('start_batting'))
    state.handle_event(_key(pygame.K_RETURN))
    assert fired == ['start_batting']


@pytest.mark.parametrize('page,prev,nxt', [(0, False, True), (1, True, True),
                                           (2, True, False)])
def test_the_pager_is_disabled_at_the_ends(page, prev, nxt):
    buttons = {b.action: b for b in
               _list(gs.GameDayResumeState, pages=3, page=page).buttons()}
    assert buttons['gd_page_prev'].enabled is prev
    assert buttons['gd_page_next'].enabled is nxt


def test_a_single_page_list_cannot_page():
    buttons = {b.action: b for b in
               _list(gs.GameDayResumeState, pages=1, page=0).buttons()}
    assert not buttons['gd_page_prev'].enabled
    assert not buttons['gd_page_next'].enabled


def test_the_pager_buttons_page_and_stop_at_the_ends():
    state = _list(gs.GameDayResumeState, pages=2, page=0)
    rects = {b.action: b.rect for b in state.buttons()}

    def click(action):
        state.handle_event(pygame.event.Event(
            pygame.MOUSEBUTTONDOWN, button=1, pos=rects[action].center))

    click('gd_page_next')
    assert state.page == 1
    click('gd_page_next')
    assert state.page == 1, "there is no third page"
    click('gd_page_prev')
    assert state.page == 0


def test_the_detail_view_has_one_button_and_it_returns_to_the_list():
    state = _list(gs.GameDayHistoryState, selected={'date': ''})
    state._pbp = SimpleNamespace(handle_event=lambda event: False)
    state._panel = lambda: state._pbp
    (back,) = state.buttons()
    state.handle_event(pygame.event.Event(
        pygame.MOUSEBUTTONDOWN, button=1, pos=back.rect.center))
    assert state.selected is None
    assert len(state.buttons()) == 3, "back on the list, with its pager"


# ── During play ──────────────────────────────────────────────────────────

def _click(pos):
    return pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=pos)


@pytest.mark.parametrize('state_cls', [gs.GameplayState, gs.VisualizationState])
def test_gameplay_shows_no_buttons(state_cls):
    """An in-game action is a key binding, not a widget. If one of these
    grows buttons, gameplay has a second way to do something a key does."""
    assert not hasattr(state_cls, 'buttons')
    assert state_cls.render_overlay is gs.GameState.render_overlay


def test_inning_end_keeps_only_continue():
    assert [b.action for b in _inning_end().buttons()] == ['continue_to_summary']


def test_continue_is_withheld_during_the_walk_off_celebration():
    """A stray click must not skip the banner reveal."""
    state = _inning_end(revealed=False)
    assert state.buttons() == []
    state.handle_event(_click(pygame.Rect(gs.InningEndState._CONTINUE_RECT).center))
    assert state.game.continued == 0


@pytest.mark.parametrize('event', [
    _click(pygame.Rect(gs.InningEndState._CONTINUE_RECT).center),
    _key(pygame.K_RETURN),
])
def test_a_click_or_enter_continues(event):
    state = _inning_end()
    state.handle_event(event)
    assert state.game.continued == 1


def test_q_does_not_continue_or_pitch_at_inning_end():
    state = _inning_end()
    state.handle_event(_key(pygame.K_q))
    assert state.game.continued == 0


def test_sandbox_keeps_only_its_selectors():
    """The pitcher switch, the pitch toggles and FIXED AIM are selections,
    not actions: no key does what they do, so they are the one sidebar left."""
    actions = [b.action for b in _sandbox().buttons()]
    assert actions
    assert {kind for kind, _name in actions} == {'pitcher', 'pitch', 'aim'}


def test_the_sidebar_lists_every_pitcher_and_the_whole_arsenal():
    seven = ('FF', 'SI', 'FC', 'SL', 'CU', 'CH', 'FS')
    actions = [b.action for b in _sandbox(seven).buttons()]
    assert [n for kind, n in actions if kind == 'pitcher'] == list(_ROSTER)
    assert [n for kind, n in actions if kind == 'pitch'] == list(seven), (
        "the old sidebar had six pitch slots and dropped the seventh")


def test_the_sidebar_shows_the_sandbox_state_as_selection():
    state = _sandbox()
    state.active_pitches = {'FF', 'CH'}
    selected = {b.action for b in state.buttons() if b.selected}
    assert selected == {('pitcher', 'sale'), ('pitch', 'FF'), ('pitch', 'CH')}


def test_selected_neighbours_do_not_merge_into_one_block():
    """Selected is a filled block. Slots that touched would read as one."""
    rects = [b.rect for b in _sandbox().buttons()]
    grown = [r.inflate(2, 2) for r in rects]
    assert not any(a.colliderect(b) for i, a in enumerate(grown)
                   for b in grown[i + 1:])


def test_clicking_the_sidebar_switches_pitcher_and_toggles_pitches():
    state = _sandbox()
    rects = {b.action: b.rect for b in state.buttons()}

    state.handle_event(_click(rects[('pitch', 'SL')].center))
    assert state.active_pitches == {'FF', 'CH', 'SI'}
    state.handle_event(_click(rects[('pitch', 'SL')].center))
    assert state.active_pitches == {'FF', 'SL', 'CH', 'SI'}

    state.handle_event(_click(rects[('pitcher', 'degrom')].center))
    assert state.game.current_pitcher is state.game.pitcher_manager.pitchers['degrom']


def test_the_last_active_pitch_cannot_be_switched_off():
    state = _sandbox(('FF', 'SL'))
    rects = {b.action: b.rect for b in state.buttons()}
    state.handle_event(_click(rects[('pitch', 'FF')].center))
    state.handle_event(_click(rects[('pitch', 'SL')].center))
    assert state.active_pitches == {'SL'}


# ── FIXED AIM ────────────────────────────────────────────────────────────

_AIM = ('aim', 'fixed')


def _motion(pos, held=True):
    return pygame.event.Event(pygame.MOUSEMOTION, pos=pos, rel=(0, 0),
                              buttons=(1 if held else 0, 0, 0))


def _release(pos):
    return pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=pos)


def _aim_on(state):
    rects = {b.action: b.rect for b in state.buttons()}
    state.handle_event(_click(rects[_AIM].center))
    assert state.aim_on
    return state


# Inside the aim area but clear of the zone's centre, so a move is visible.
_ZONE_SPOT = (600, 450)


@pytest.mark.parametrize('pitches', [('FF', 'SL', 'CH', 'SI'),
                                     ('FF', 'SI', 'FC', 'SL', 'CU', 'CH', 'FS')])
def test_fixed_aim_sits_one_slot_below_the_whole_arsenal(pitches):
    buttons = _sandbox(pitches).buttons()
    aim = next(b.rect for b in buttons if b.action == _AIM)
    lowest_pitch = max(b.rect.bottom for b in buttons if b.action[0] == 'pitch')
    assert aim.top - lowest_pitch >= gs.SandboxGameplayState.SIDEBAR_STEP


def test_clicking_fixed_aim_toggles_it_and_shows_it_selected():
    state = _sandbox()
    assert not state.aim_on
    assert _AIM not in {b.action for b in state.buttons() if b.selected}
    _aim_on(state)
    assert _AIM in {b.action for b in state.buttons() if b.selected}
    state.handle_event(_click({b.action: b.rect for b in state.buttons()}[_AIM].center))
    assert not state.aim_on


def test_with_the_aim_on_a_click_by_the_zone_places_it():
    state = _aim_on(_sandbox())
    state.handle_event(_click(_ZONE_SPOT))
    assert state.aim_ft == DEFAULT_CAMERA.screen_to_world_at_plate(*_ZONE_SPOT)
    assert state._aim_px() == pytest.approx(_ZONE_SPOT, abs=1e-9)


def test_a_zone_click_moves_nothing_with_the_aim_off():
    state = _sandbox()
    state.handle_event(_click(_ZONE_SPOT))
    assert state.aim_ft == state.AIM_DEFAULT_FT


def test_a_hidden_sidebar_takes_no_aiming_clicks_and_draws_no_crosshair():
    state = _sandbox(ui_visible=False)
    state.aim_on = True
    state.handle_event(_click(_ZONE_SPOT))
    assert state.aim_ft == state.AIM_DEFAULT_FT
    assert state._visible_aim_px() is None


def test_a_click_outside_the_aim_area_is_ignored():
    state = _aim_on(_sandbox())
    for far in [(300, 450), (960, 450), (630, 120), (630, 700)]:
        assert not state._in_aim_area(far), far
        state.handle_event(_click(far))
    assert state.aim_ft == state.AIM_DEFAULT_FT


def test_dragging_the_aim_past_the_edge_holds_it_on_the_edge():
    """Screen-right is the first-base side, world -x, and screen-up is up."""
    state = _aim_on(_sandbox())
    state.handle_event(_click(_ZONE_SPOT))
    state.handle_event(_motion((1250, 10)))
    assert state.aim_ft == (-state.AIM_X_LIMIT_FT, state.AIM_Z_RANGE_FT[1])
    state.handle_event(_motion((10, 710)))
    assert state.aim_ft == (state.AIM_X_LIMIT_FT, state.AIM_Z_RANGE_FT[0])

    # Let go: moving the pointer no longer moves the aim.
    state.handle_event(_release((10, 710)))
    state.handle_event(_motion(_ZONE_SPOT, held=False))
    assert state.aim_ft == (state.AIM_X_LIMIT_FT, state.AIM_Z_RANGE_FT[0])


def test_a_drag_that_never_started_in_the_area_moves_nothing():
    state = _aim_on(_sandbox())
    state.handle_event(_click((300, 450)))
    state.handle_event(_motion(_ZONE_SPOT))
    assert state.aim_ft == state.AIM_DEFAULT_FT


def test_the_aim_stays_put_through_a_pitcher_switch():
    state = _aim_on(_sandbox())
    state.handle_event(_click(_ZONE_SPOT))
    placed = state.aim_ft
    rects = {b.action: b.rect for b in state.buttons()}
    state.handle_event(_click(rects[('pitcher', 'degrom')].center))
    assert state.aim_on and state.aim_ft == placed


def test_leaving_sandbox_takes_the_crosshair_off_the_shared_field():
    state = _aim_on(_sandbox())
    state.game.field_renderer = SimpleNamespace(aim_marker=state._aim_px())
    state.exit()
    assert state.game.field_renderer.aim_marker is None


def test_a_new_session_starts_with_the_aim_off_and_centred():
    state = _aim_on(_sandbox())
    state.handle_event(_click(_ZONE_SPOT))
    state.reset_aim()
    assert not state.aim_on and state.aim_ft == state.AIM_DEFAULT_FT


def test_a_hidden_sidebar_is_not_drawn_and_takes_no_clicks():
    """H hides the sidebar with the HUD. What cannot be seen must not be
    clickable, or a swing-side click changes the pitcher."""
    state = _sandbox(ui_visible=False)
    rects = {b.action: b.rect for b in state.buttons()}
    state.handle_event(_click(rects[('pitcher', 'degrom')].center))
    assert state.game.current_pitcher is state.game.pitcher_manager.pitchers['sale']

    surface = pygame.Surface((gdt.SCREEN_W, gdt.SCREEN_H))
    state.render_overlay(surface)
    assert not pygame.surfarray.array3d(surface).any()

    _sandbox(ui_visible=True).render_overlay(surface)
    assert pygame.surfarray.array3d(surface).any(), "the control case draws"


def test_the_sidebar_and_continue_are_drawn_above_the_hud():
    """They go in `render_overlay`, which the frame draws after the HUD."""
    assert gs.SandboxGameplayState.render_overlay is not gs.GameState.render_overlay
    assert gs.InningEndState.render_overlay is not gs.GameState.render_overlay


# ── A click must not carry into the next screen ──────────────────────────

def _manager(monkeypatch, now):
    """A `GameStateManager` around one stub state, on a clock the test owns."""
    from strikefactor.gameplay.game_state_manager import GameStateManager

    monkeypatch.setattr(pygame.time, 'get_ticks', lambda: now[0])
    events = []
    state = SimpleNamespace(enter=lambda: None, exit=lambda: None,
                            handle_event=lambda e: events.append(e) or True)
    manager = object.__new__(GameStateManager)
    manager.states = {'next': state}
    manager.current_state = None
    manager.current_state_name = ""
    manager._clicks_from_ms = 0
    return manager, events


def test_the_second_half_of_a_double_click_does_not_reach_the_new_screen(monkeypatch):
    """The first press changes the screen; the second arrives a moment later
    and would land on whatever the new screen has under the pointer."""
    now = [1000]
    manager, events = _manager(monkeypatch, now)
    manager.change_state('next')

    now[0] += 150
    manager.handle_event(_click((1100, 660)))
    assert events == []

    now[0] += manager.CLICK_GUARD_MS
    manager.handle_event(_click((1100, 660)))
    assert len(events) == 1


def test_the_click_guard_holds_back_only_clicks(monkeypatch):
    """Keys were typed at this screen, not carried from the last one."""
    now = [1000]
    manager, events = _manager(monkeypatch, now)
    manager.change_state('next')
    manager.handle_event(_key(pygame.K_RETURN))
    assert len(events) == 1


def test_the_main_menu_s_settings_button_is_not_over_a_reset_button():
    """SETTINGS opens a screen with a footer of its own. What sits under the
    pointer there must be navigation, never RESET DEFAULTS, which a slow
    double-click would otherwise fire with no confirmation."""
    settings = next(b.rect for b in gs.ModeSelectState(_game()).buttons()
                    if b.action == 'settings')
    under = {b.action for b in SettingsPanel().footer_buttons()
             if b.rect.colliderect(settings)}
    assert under == {'key_bindings'}
