import pytest

from ahmad.intents import (
    COMMANDS,
    DASHBOARD,
    is_kill,
    match_command,
    match_fact,
    normalise,
    page_asked,
    split_override,
)


@pytest.mark.parametrize(
    "said",
    [
        "stop everything",
        "Ahmad, stop everything!",
        "okay ahmad stop all",
        "please just STOP EVERYTHING now",
        "halt everything",
        "emergency stop",
        "can you stop everything you're doing",
    ],
)
def test_kill_switch_fires_anywhere(said):
    assert is_kill(said)


@pytest.mark.parametrize(
    "said", ["stop allowing that", "don't stop", "everything is fine", "stop at all costs"]
)
def test_kill_switch_needs_whole_words(said):
    # "stop at all costs" is a known false negative we accept; the phrase must be adjacent
    assert not is_kill(said)


def test_normalise():
    assert normalise("Hey Ahmad, what's the TIME?") == "whats the time"
    assert normalise("Ahmed: start fresh.") == "start fresh"


@pytest.mark.parametrize(("name", "phrase"), [(n, p) for n, (_, ps) in COMMANDS.items() for p in ps])
def test_every_command_phrasing(name, phrase):
    cmd = match_command(f"Ahmad, {phrase}, please.")
    assert cmd is not None and cmd.name == name


def test_commands_need_the_whole_utterance():
    assert match_command("can you resume the download") is None
    assert match_command("start fresh with the essay") is None


def test_loosening_commands_are_marked():
    loosening = {n for n, (loose, _) in COMMANDS.items() if loose}
    assert loosening == {"resume", "resume_autonomy", "text_control_on"}


@pytest.mark.parametrize(
    ("said", "brain", "rest"),
    [
        ("Use Claude for this, plan my week", "claude", "plan my week"),
        ("plan my week, use claude", "claude", "plan my week"),
        ("tell me a joke, do it locally", "local", "tell me a joke"),
        ("use NIM: what's a haiku", "nim", "what's a haiku"),
        ("use Claude for this, plan my week, do it locally", "local", "use Claude for this, plan my week"),
        ("do it locally, use nim for this", "local", "use nim for this"),
        ("what's a haiku", None, "what's a haiku"),
        ("is there a good cafe locally", None, "is there a good cafe locally"),  # part of the question
    ],
)
def test_brain_override(said, brain, rest):
    assert split_override(said) == (brain, rest)


@pytest.mark.parametrize("phrase", DASHBOARD)
def test_every_dashboard_phrasing(phrase):
    assert page_asked(phrase)
    assert page_asked(f"Hey Ahmad, please {phrase}!")
    assert page_asked(f"{phrase}, please")


@pytest.mark.parametrize(
    "said",
    [
        "what is on my dashboard tomorrow",
        "the dashboard looks ugly",
        "show the dashboard and open notepad",
        "show the dashboards",
        "dashboard looks ugly",
        "show me the budget",
        "",
    ],
)
def test_dashboard_needs_the_whole_utterance(said):
    assert not page_asked(said)


@pytest.mark.parametrize(
    ("said", "page"),
    [
        ("Ahmad, go to the chat", "chat"),
        ("open details please", "details"),
        ("show me my reminders", "reminders"),
        ("show my videos", "videos"),
        ("go home", "dashboard"),
        ("Ahmad, open the Ahmad tab", "ahmad"),
        ("show me the ahmad page please", "ahmad"),
        ("open ahmad", None),  # the program
        ("open my videos", None),  # the folder on the laptop
        ("what are my reminders", None),  # answered aloud
        ("show me the details of the plan", None),
    ],
)
def test_pages_that_can_be_asked_for(said, page):
    assert page_asked(said) == page


@pytest.mark.parametrize(
    "said", ["how do I use Claude Code", "how do I use Claude?", "should I ask Claude or ChatGPT about taxes"]
)
def test_a_question_about_a_brain_does_not_force_it(said):
    assert split_override(said) == (None, said)


def test_a_fact_after_a_colon_is_a_fact():
    assert match_fact("remember: I am diabetic") == ("add", "I am diabetic")


@pytest.mark.parametrize(
    ("said", "brain"),
    [
        ("my diary is private, keep it local please", "local"),
        ("summarise this but keep it local thanks", "local"),
        ("eh ask Claude what a monad is", "claude"),
        ("plan my week, use Claude please", "claude"),
    ],
)
def test_a_forced_brain_is_heard_with_a_polite_word_around_it(said, brain):
    assert split_override(said)[0] == brain
