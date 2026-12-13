import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from echo.config import find_config_file, load_config, parse_debounce
from echo.interactive import InteractiveController
from echo.interpolator import interpolate_command
from echo.watcher import CommandRunnerHandler, format_duration, main, parse_cli_rule


def test_parse_debounce():
    # Number >= 10 is milliseconds
    assert parse_debounce(250) == 0.25
    assert parse_debounce(1000) == 1.0

    # Number < 10 is seconds
    assert parse_debounce(0.5) == 0.5
    assert parse_debounce(2.0) == 2.0

    # Strings
    assert parse_debounce("300ms") == 0.3
    assert parse_debounce("1.5s") == 1.5
    assert parse_debounce("500") == 0.5
    assert parse_debounce("2") == 2.0

    # Defaults and edge cases
    assert parse_debounce(None) == 0.25
    assert parse_debounce(-10) == 0.25
    assert parse_debounce("invalid") == 0.25


def test_format_duration():
    assert "µs" in format_duration(0.0005)
    assert "ms" in format_duration(0.042)
    assert "s" in format_duration(1.23)


def test_interpolate_command():
    test_path = os.path.join("src", "echo", "watcher.py")
    cmd = "run --file {file} --base {basename} --stem {stem} --ext {ext} --event {event}"
    result = interpolate_command(
        cmd,
        test_path,
        base_path=".",
        event_type="created")

    assert "watcher.py" in result
    assert "--stem watcher" in result
    assert "--ext py" in result
    assert "--event created" in result

    # When no placeholders exist
    static_cmd = "pytest tests/"
    assert interpolate_command(static_cmd, test_path) == static_cmd

    # Shell variables or regex should be untouched
    complex_cmd = "echo ${VAR} && grep -E 'foo{1,3}' {basename}"
    res = interpolate_command(complex_cmd, test_path)
    assert "${VAR}" in res
    assert "foo{1,3}" in res
    assert "watcher.py" in res


def test_load_config_json(tmp_path: Path):
    cfg_file = tmp_path / ".echorc.json"
    data = {
        "cmd": "npm test",
        "debounce": "500ms",
        "clear": True,
        "bell": True,
        "ignore": ["build/**", "dist/**"],
        "rules": [
            {"patterns": ["*.py"], "cmd": "pytest {file}"}
        ]
    }
    cfg_file.write_text(json.dumps(data), encoding="utf-8")

    loaded = load_config(search_dir=str(tmp_path))
    assert loaded["cmd"] == "npm test"
    assert loaded["debounce_sec"] == 0.5
    assert loaded["clear"] is True
    assert loaded["bell"] is True
    assert loaded["ignore"] == ["build/**", "dist/**"]
    assert len(loaded["rules"]) == 1
    assert loaded["rules"][0]["cmd"] == "pytest {file}"


def test_load_config_pyproject_toml(tmp_path: Path):
    toml_file = tmp_path / "pyproject.toml"
    toml_content = """
[project]
name = "demo"

[tool.echo]
cmd = "pytest"
debounce = 400
clear = true
ignore = "tmp/*,logs/*"
"""
    toml_file.write_text(toml_content, encoding="utf-8")

    loaded = load_config(search_dir=str(tmp_path))
    assert loaded["cmd"] == "pytest"
    assert loaded["debounce_sec"] == 0.4
    assert loaded["clear"] is True
    assert loaded["ignore"] == ["tmp/*", "logs/*"]


def test_find_config_file_explicit(tmp_path: Path):
    custom_cfg = tmp_path / "custom.json"
    custom_cfg.write_text("{}", encoding="utf-8")
    assert find_config_file(str(custom_cfg)) == custom_cfg
    assert find_config_file(str(tmp_path / "missing.json")) is None


def test_rule_based_dispatch():
    rules = [
        {"patterns": ["*.py", "tests/*.py"], "cmd": "pytest {basename}"},
        {"patterns": ["*.ts", "*.tsx"], "cmd": "tsc --noEmit"},
    ]
    handler = CommandRunnerHandler(command="default-cmd", rules=rules)

    assert handler._resolve_command("src/main.py") == "pytest main.py"
    assert handler._resolve_command("src/index.ts") == "tsc --noEmit"
    assert handler._resolve_command("src/style.css") == "default-cmd"


def test_toggle_pause():
    handler = CommandRunnerHandler("echo test")
    assert handler.is_paused is False

    # Pause
    paused = handler.toggle_pause()
    assert paused is True
    assert handler.is_paused is True

    # When paused, events should be ignored
    mock_event = MagicMock()
    mock_event.is_directory = False
    mock_event.event_type = "modified"
    mock_event.src_path = "valid.py"
    handler.on_any_event(mock_event)
    assert handler.debounce_thread is None

    # Resume
    resumed = handler.toggle_pause()
    assert resumed is False
    assert handler.is_paused is False


def test_force_run():
    handler = CommandRunnerHandler("echo 1")
    handler.force_run("manual-test")
    assert handler.last_event_path == "manual-test"
    assert handler.debounce_thread is not None
    handler.shutdown()
    if handler.debounce_thread:
        handler.debounce_thread.join(timeout=1.0)


def test_parse_cli_rule():
    rule = parse_cli_rule("*.py,tests/*.py:pytest {file}")
    assert rule["patterns"] == ["*.py", "tests/*.py"]
    assert rule["cmd"] == "pytest {file}"

    with pytest.raises(Exception):
        parse_cli_rule("invalid_no_colon")


def test_interactive_controller_dispatch():
    rerun_mock = MagicMock()
    clear_mock = MagicMock()
    pause_mock = MagicMock()
    help_mock = MagicMock()
    quit_mock = MagicMock()

    ctrl = InteractiveController(
        on_rerun=rerun_mock,
        on_clear=clear_mock,
        on_toggle_pause=pause_mock,
        on_help=help_mock,
        on_quit=quit_mock,
    )

    ctrl._dispatch_key("r")
    rerun_mock.assert_called_once()

    ctrl._dispatch_key("c")
    clear_mock.assert_called_once()

    ctrl._dispatch_key("p")
    pause_mock.assert_called_once()

    ctrl._dispatch_key("h")
    help_mock.assert_called_once()

    ctrl._dispatch_key("q")
    quit_mock.assert_called_once()


def test_main_cli_help(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    captured = capsys.readouterr().out
    assert "--debounce" in captured
    assert "--rule" in captured
    assert "--clear" in captured
    assert "--initial" in captured


def test_main_cli_no_command_error(capsys):
    with patch("echo.config.find_config_file", return_value=None):
        with pytest.raises(SystemExit) as exc:
            main([])
        assert exc.value.code == 1


def test_main_cli_initial_run():
    with patch("echo.watcher.Observer") as mock_obs_cls, \
            patch("echo.watcher.CommandRunnerHandler") as mock_h_cls, \
            patch("echo.watcher.console.print"), \
            patch("time.sleep", side_effect=KeyboardInterrupt):

        mock_obs = MagicMock()
        mock_obs_cls.configure_mock(return_value=mock_obs)
        mock_h = MagicMock()
        mock_h_cls.configure_mock(return_value=mock_h)

        main(["--cmd", "pytest", "--initial", "--no-interactive"])

        assert mock_h.force_run.call_count == 1
        assert mock_obs.start.call_count == 1
        assert mock_obs.stop.call_count == 1


def test_unicode_fallbacks_v1():
    import io

    from echo.watcher import EchoConsole

    raw_buffer = io.BytesIO()
    text_stream = io.TextIOWrapper(raw_buffer, encoding="ascii")
    test_console = EchoConsole(file=text_stream, legacy_windows=False)

    test_console.print("Status: ⏱ 🔔 ⏸ ▶")
    text_stream.flush()
    raw_buffer.seek(0)
    output = raw_buffer.read().decode("ascii")

    assert "[T]" in output
    assert "[BELL]" in output
    assert "[PAUSE]" in output
    assert "[PLAY]" in output


def test_command_runner_bell_and_clear():
    with patch("echo.watcher.console.clear") as mock_clear, \
            patch("echo.watcher.sys.stdout.write") as mock_stdout_write:
        handler = CommandRunnerHandler(
            "echo test_flags", bell=True, clear_screen=True)
        handler._run_command("test.txt")
        if handler.current_process:
            handler.current_process.wait()
        handler.shutdown()

        mock_clear.assert_called_once()
        mock_stdout_write.assert_any_call("\a")


def test_main_cli_with_rules_and_no_recursive():
    with patch("echo.watcher.Observer") as mock_obs_cls, \
            patch("echo.watcher.CommandRunnerHandler") as mock_h_cls, \
            patch("echo.watcher.console.print"), \
            patch("time.sleep", side_effect=KeyboardInterrupt):

        mock_obs = MagicMock()
        mock_obs_cls.configure_mock(return_value=mock_obs)
        mock_h = MagicMock()
        mock_h_cls.configure_mock(return_value=mock_h)

        main(["--rule",
              "*.py:pytest {file}",
              "--no-recursive",
              "--no-interactive"])

        assert mock_obs.schedule.call_count == 1
        # Check recursive=False
        _, kwargs = mock_obs.schedule.call_args
        assert kwargs.get("recursive") is False


def test_print_hotkey_help():
    from echo.watcher import print_hotkey_help
    with patch("echo.watcher.console.print") as mock_print:
        print_hotkey_help()
        mock_print.assert_called_once()
        assert "Interactive Shortcuts" in mock_print.call_args[0][0]


def test_interpolate_command_recursive_bug():
    test_path = "test_{event}.py"
    cmd = "echo {file} {event}"
    result = interpolate_command(
        cmd,
        test_path,
        base_path=".",
        event_type="created")

    assert result == "echo test_{event}.py created"


def test_interpolate_command_recursive_bug_with_braces():
    test_path = "test_{ext}_file.txt"
    cmd = "echo {file} {ext}"
    result = interpolate_command(
        cmd,
        test_path,
        base_path=".",
        event_type="created")

    assert result == "echo test_{ext}_file.txt txt"

def test_interpolate_command_edge_cases():
    cmd = "echo {file} {file}"
    result = interpolate_command(cmd, "test.txt")
    assert result == "echo test.txt test.txt"

    cmd = "echo {unknown}"
    result = interpolate_command(cmd, "test.txt")
    assert result == "echo {unknown}"

    cmd = "echo {file"
    result = interpolate_command(cmd, "test.txt")
    assert result == "echo {file"


def test_parse_debounce_bool_and_non_finite():
    assert parse_debounce(True) == 0.25
    assert parse_debounce(False) == 0.25
    assert parse_debounce(float("nan")) == 0.25
    assert parse_debounce(float("inf")) == 0.25
    assert parse_debounce("nanms") == 0.25
    assert parse_debounce("infs") == 0.25
    assert parse_debounce("nan") == 0.25


def test_load_config_sanitizes_invalid_types(tmp_path: Path):
    cfg_file = tmp_path / ".echorc.json"
    cfg_file.write_text(json.dumps({"cmd": "pytest", "rules": "bad", "path": None}), encoding="utf-8")

    loaded = load_config(search_dir=str(tmp_path))
    assert loaded["rules"] == []
    assert loaded["path"] == "."


def test_empty_ignore_patterns_are_filtered():
    handler = CommandRunnerHandler("echo 1", ignore_patterns=["", "  ", "./", "/"])
    assert "" not in handler.simple_exact_ignores
    assert handler._is_ignored("/abs/path/file.py") is False
    assert handler._is_ignored("a//b.py") is False


def test_rule_dispatch_stops_on_first_matching_rule():
    rules = [
        {"patterns": ["*.py"], "cmd": "default-cmd"},
        {"patterns": ["*.py"], "cmd": "other-cmd"},
    ]
    handler = CommandRunnerHandler(command="default-cmd", rules=rules)
    assert handler._resolve_command("app.py") == "default-cmd"


def test_windows_quit_exits_main_loop():
    import threading

    captured_on_quit = []

    class FakeController:
        def __init__(self, *, on_quit, **_kwargs):
            captured_on_quit.append(on_quit)

        def start(self):
            threading.Timer(0.05, captured_on_quit[0]).start()
            return True

        def stop(self):
            pass

    with patch("echo.watcher.Observer") as mock_obs_cls, \
            patch("echo.watcher.CommandRunnerHandler") as mock_h_cls, \
            patch("echo.watcher.InteractiveController", FakeController), \
            patch("echo.watcher.console.print"), \
            patch("platform.system", return_value="Windows"):

        mock_obs = MagicMock()
        mock_obs_cls.return_value = mock_obs
        mock_h = MagicMock()
        mock_h_cls.return_value = mock_h

        main(["--cmd", "pytest"])

        mock_obs.stop.assert_called_once()
        mock_obs.join.assert_called_once()
        mock_h.shutdown.assert_called_once()


def test_interactive_windows_ignores_extended_scan_codes():
    import sys
    import types

    help_mock = MagicMock()
    quit_mock = MagicMock()
    ctrl = InteractiveController(
        on_rerun=MagicMock(),
        on_clear=MagicMock(),
        on_toggle_pause=MagicMock(),
        on_help=help_mock,
        on_quit=quit_mock,
    )

    # Simulate Up arrow ('\xe0', 'H') followed by 'q'
    keys = iter(["\xe0", "H", "q"])
    fake_msvcrt = types.SimpleNamespace(
        kbhit=lambda: True,
        getwch=lambda: next(keys),
    )

    def stop_on_quit():
        quit_mock()
        ctrl.stop()

    ctrl.on_quit = stop_on_quit

    with patch.dict(sys.modules, {"msvcrt": fake_msvcrt}):
        ctrl._listen_windows()

    help_mock.assert_not_called()
    quit_mock.assert_called_once()


def test_interactive_posix_ignores_ansi_escape_sequences_and_handles_eof():
    import sys
    import types

    rerun_mock = MagicMock()
    clear_mock = MagicMock()
    pause_mock = MagicMock()
    help_mock = MagicMock()
    quit_mock = MagicMock()
    ctrl = InteractiveController(
        on_rerun=rerun_mock,
        on_clear=clear_mock,
        on_toggle_pause=pause_mock,
        on_help=help_mock,
        on_quit=quit_mock,
    )

    # Stream: Right arrow, F1, F2, F3, Home, Ctrl+Right, valid 'r', then EOF ('')
    stream_chars = list("\x1b[C\x1bOP\x1bOQ\x1bOR\x1bOH\x1b[1;5Cr") + [""]
    idx = 0

    class FakeStdin:
        def fileno(self):
            return 0

        def read(self, n=1):
            nonlocal idx
            if idx < len(stream_chars):
                ch = stream_chars[idx]
                idx += 1
                return ch
            return ""

    fake_stdin = FakeStdin()
    tcsetattr_mock = MagicMock()
    fake_select = types.SimpleNamespace(select=lambda r, w, x, t: (r, [], []))
    fake_termios = types.SimpleNamespace(
        TCSADRAIN=1,
        tcgetattr=lambda _fd: ["saved"],
        tcsetattr=tcsetattr_mock,
    )
    fake_tty = types.SimpleNamespace(setcbreak=MagicMock())

    with patch.dict(
        sys.modules,
        {"select": fake_select, "termios": fake_termios, "tty": fake_tty},
    ), patch.object(sys, "stdin", fake_stdin):
        ctrl._listen_posix()

    clear_mock.assert_not_called()
    pause_mock.assert_not_called()
    help_mock.assert_not_called()
    quit_mock.assert_not_called()
    rerun_mock.assert_called_once()
    tcsetattr_mock.assert_called_once_with(0, 1, ["saved"])


def test_interactive_stop_joins_listener_thread():
    import threading

    finished = threading.Event()
    ctrl = InteractiveController(
        on_rerun=MagicMock(),
        on_clear=MagicMock(),
        on_toggle_pause=MagicMock(),
        on_help=MagicMock(),
        on_quit=MagicMock(),
    )

    def fake_loop():
        ctrl.shutdown_event.wait(timeout=1.0)
        finished.set()

    ctrl.listener_thread = threading.Thread(target=fake_loop, daemon=True)
    ctrl.listener_thread.start()
    ctrl.stop()

    assert finished.is_set()
    assert not ctrl.listener_thread.is_alive()


def test_posix_sigterm_exits_main_loop_cleanly():
    import signal
    import threading

    registered_handlers = {}

    def fake_signal(sig, handler):
        registered_handlers[sig] = handler

    with patch("echo.watcher.Observer") as mock_obs_cls, \
            patch("echo.watcher.CommandRunnerHandler") as mock_h_cls, \
            patch("echo.watcher.console.print"), \
            patch("platform.system", return_value="Linux"), \
            patch("signal.signal", side_effect=fake_signal):

        mock_obs = MagicMock()
        mock_obs_cls.return_value = mock_obs
        mock_h = MagicMock()
        mock_h_cls.return_value = mock_h

        def trigger_sigterm():
            handler = registered_handlers.get(signal.SIGTERM)
            if handler:
                handler(signal.SIGTERM, None)

        timer = threading.Timer(0.05, trigger_sigterm)
        timer.start()
        try:
            main(["--cmd", "pytest", "--no-interactive"])
        finally:
            timer.cancel()

        mock_obs.stop.assert_called_once()
        mock_obs.join.assert_called_once()
        mock_h.shutdown.assert_called_once()


def test_main_escapes_config_path_and_handles_closed_stdin(tmp_path: Path):
    import sys

    bracket_dir = tmp_path / "[project]"
    bracket_dir.mkdir()
    cfg_file = bracket_dir / ".echorc.json"
    cfg_file.write_text(json.dumps({"cmd": "pytest"}), encoding="utf-8")

    class ClosedStdin:
        def isatty(self):
            raise ValueError("I/O operation on closed file")

    with patch("echo.watcher.Observer") as mock_obs_cls, \
            patch("echo.watcher.CommandRunnerHandler") as mock_h_cls, \
            patch("time.sleep", side_effect=KeyboardInterrupt), \
            patch.object(sys, "stdin", ClosedStdin()):

        mock_obs = MagicMock()
        mock_obs_cls.return_value = mock_obs
        mock_h = MagicMock()
        mock_h_cls.return_value = mock_h

        main(["--config", str(cfg_file)])
        mock_obs.start.assert_called_once()
        mock_h.shutdown.assert_called_once()


def test_main_initial_not_run_when_observer_start_fails():
    with patch("echo.watcher.Observer") as mock_obs_cls, \
            patch("echo.watcher.CommandRunnerHandler") as mock_h_cls, \
            patch("echo.watcher.console.print"):

        mock_obs = MagicMock()
        mock_obs.start.side_effect = OSError(28, "Inotify watch limit reached")
        mock_obs_cls.return_value = mock_obs
        mock_h = MagicMock()
        mock_h_cls.return_value = mock_h

        with pytest.raises(SystemExit) as exc:
            main(["--cmd", "pytest", "--initial", "--no-interactive"])
        assert exc.value.code == 1
        mock_h.force_run.assert_not_called()


def test_parse_debounce_negative_strings():
    assert parse_debounce("-10") == 0.25
    assert parse_debounce("-50ms") == 0.25
    assert parse_debounce("-1.5s") == 0.25


def test_load_config_pyproject_without_tool_echo_and_invalid_cmd(tmp_path: Path):
    toml_file = tmp_path / "pyproject.toml"
    toml_file.write_text('[project]\nname = "demo"\n', encoding="utf-8")
    loaded = load_config(search_dir=str(tmp_path))
    assert loaded["_loaded_from"] is None
    assert loaded["cmd"] is None

    json_file = tmp_path / ".echorc.json"
    json_file.write_text(json.dumps({"cmd": 123}), encoding="utf-8")
    loaded_json = load_config(search_dir=str(tmp_path))
    assert loaded_json["cmd"] is None


def test_resolve_command_ignores_malformed_rules_and_cli_rule_validation():
    import argparse

    rules = [
        {"patterns": 123, "cmd": "bad1"},
        {"patterns": [None, "*.py"], "cmd": 456},
        {"patterns": [123, "*.py"], "cmd": "pytest {basename}"},
    ]
    handler = CommandRunnerHandler(command="default-cmd", rules=rules)
    assert handler._resolve_command("src/app.py") == "pytest app.py"

    with pytest.raises(argparse.ArgumentTypeError):
        parse_cli_rule(":pytest")
    with pytest.raises(argparse.ArgumentTypeError):
        parse_cli_rule("*.py:")
