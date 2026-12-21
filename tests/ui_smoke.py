"""Run manually in an Omarchy session. Isolated state; no agent or real sync."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin"))
from app import Application, SettingsWindow, Gtk, Gdk, GLib, LayerShell
from core import AGENTS, ROOT, RpcError, private_write, publication_note, read_json, workflow_digest, workflow_text
from context import repository_state
import usage
from claude_client import ClaudeClient
from conversation_history import SWITCH_ROLE

CLAUDE_MODELS = [
    {"model": "", "displayName": "Default", "supportedReasoningEfforts": [{"reasoningEffort": "high"}]},
    {"model": "opus", "displayName": "Opus with a very long display name", "supportedReasoningEfforts": [
        {"reasoningEffort": e} for e in ("low", "medium", "high", "xhigh", "max")]},
    {"model": "haiku", "displayName": "Haiku", "supportedReasoningEfforts": []},
]


def widgets(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from widgets(child)
        child = child.get_next_sibling()


def wait(predicate, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        while GLib.MainContext.default().iteration(False):
            pass
        if predicate():
            return
        time.sleep(.02)
    raise AssertionError("UI condition timed out")


with tempfile.TemporaryDirectory(prefix="agent-settings-ui-") as temp:
    env = {key: str(Path(temp) / name) for key, name in [
        ("XDG_CONFIG_HOME", "config"), ("XDG_STATE_HOME", "state"), ("XDG_DATA_HOME", "data"),
        ("CODEX_HOME", "codex")]}
    # Another client wrote an older catalog that lacks the user's saved model.
    private_write(Path(env["CODEX_HOME"]) / "models_cache.json",
                  {"models": [{"slug": "older", "visibility": "list"}]})
    private_write(Path(env["XDG_CONFIG_HOME"]) / "omarchy-agent-settings/settings.json",
                  {"agent": "codex", "selections": {"codex": {"model": "gpt-6.3-astra", "effort": "ultra"}}})
    levels = ["low", "medium", "high", "xhigh", "max", "ultra", "persistent"]
    codex_models = [{"model": "gpt-6.3-astra", "displayName": "GPT-6.3-Astra",
                     "supportedReasoningEfforts": [{"reasoningEffort": e} for e in levels]}]
    with patch.dict(os.environ, env), patch("app.agent_executable", side_effect=lambda agent: sys.executable if agent in {"codex", "claude"} else None), patch("app.CodexClient") as client_constructor, patch(
        "app.discover_models", return_value=codex_models
    ) as discover:
        application = Gtk.Application(application_id="org.omarchy.AgentSettings.Test")
        application.register(None)
        window = SettingsWindow(application)
        assert not window.effort_select.get_sensitive()
        window.save_settings()
        assert json.loads(window.settings_file.read_text())["selections"]["codex"]["effort"] == "ultra"
        wait(lambda: "codex" not in window.catalog_pending)
        discover.assert_called_once_with("codex", sys.executable)
        assert window.effort_select.get_sensitive() and window.effort_values == [""] + levels
        assert window.selection() == ("gpt-6.3-astra", "ultra")
        window.effort_select.set_selected(window.effort_values.index("persistent"))
        discover.side_effect = RuntimeError("Offline")
        window.refresh_models_button.emit("clicked")
        wait(lambda: "codex" not in window.catalog_pending)
        assert window.selection() == ("gpt-6.3-astra", "persistent") and "codex" in window.catalog_errors
        discover.side_effect = None
        window.refresh_models_button.emit("clicked")
        wait(lambda: "codex" not in window.catalog_pending)
        assert window.selection() == ("gpt-6.3-astra", "persistent") and "codex" not in window.catalog_errors
        assert discover.call_count == 3
        # A late background result must not replace the connected server's list.
        discover.return_value = [{"model": "older", "displayName": "Older"}]
        window.refresh_models_button.emit("clicked")
        window.connected_models([dict(codex_models[0], isDefault=True)])
        wait(lambda: "codex" not in window.catalog_pending)
        assert window.selection() == ("gpt-6.3-astra", "persistent")
        window.model_select.set_selected(0)
        assert window.selection() == ("", "persistent")
        discover.reset_mock()
        discover.return_value = CLAUDE_MODELS
        # Exercise handlers explicitly without consuming real desktop input
        # or letting concurrent mouse/keyboard activity dismiss the fixture.
        LayerShell.set_keyboard_mode(window, LayerShell.KeyboardMode.NONE)
        window.set_can_target(False)
        # GTK can still dispatch a root capture gesture with can_target=False.
        # Exercise dismissal handlers below without real desktop input racing
        # this fixture and closing a mocked client halfway through a test.
        for controller in list(window.observe_controllers()):
            if isinstance(controller, (Gtk.GestureClick, Gtk.EventControllerKey)):
                window.remove_controller(controller)
        window.present()
        assert window.vte is None, "Native conversations must not initialize VTE"
        assert json.loads(window.attention_file.read_text())["opened"]
        client_constructor.assert_not_called()
        wait(lambda: bool(window.panels))
        assert LayerShell.is_layer_window(window)
        assert not window.get_decorated()
        assert len(application.get_windows()) == 1, "Setup must stay in one tiling window"
        window.setup()
        assert len(window.panels) == 1
        entries = [w for w in widgets(window.setup_panel) if isinstance(w, Gtk.Entry)]
        entries[0].set_text("sample/dotfiles")
        from i18n import tr
        buttons = [w for w in widgets(window.setup_panel) if isinstance(w, Gtk.Button)]
        next(w for w in buttons if w.get_label() == tr("Use repository")).emit("clicked")
        assert window.settings["repository"] == "https://github.com/sample/dotfiles"
        assert not window.panels
        assert window.send_button.get_sensitive(), "First request can start Codex on demand"
        # The optional review lives in Settings, never runs merely on opening,
        # and uses the repository entered in the form.
        with patch.object(window, 'submit', return_value=True) as submit_review:
            window.setup()
            submit_review.assert_not_called()
            review = next(w for w in widgets(window.setup_panel)
                          if isinstance(w, Gtk.Button) and w.get_label() == tr('Review existing customizations'))
            assert review.get_sensitive()
            wait(lambda: review.get_mapped() and review.get_height() > 0)
            entries = [w for w in widgets(window.setup_panel) if isinstance(w, Gtk.Entry)]
            entries[0].set_text('invalid')
            review.emit('clicked')
            submit_review.assert_not_called()
            assert window.setup_panel in window.panels
            entries[0].set_text('sample/dotfiles')
            review.emit('clicked')
            submit_review.assert_called_once_with(tr('Review my existing customizations'), review_existing=True)
            assert not window.panels
        window.ready = True
        window.update_models([{"model": "sample-model", "displayName": "Sample model",
                               "supportedReasoningEfforts": [{"reasoningEffort": "low"}, {"reasoningEffort": "high"}]}])
        window.model_select.set_selected(1)
        window.effort_select.set_selected(2)
        assert window.selection() == ("sample-model", "high")
        def settle():
            until = time.monotonic() + .15
            wait(lambda: time.monotonic() >= until)
        def geometry():
            result = []
            for widget in (window.popup_card, window.controls, window.agent_select,
                           window.model_select, window.effort_select, window.input_area,
                           window.terminal_button):
                ok, bounds = widget.compute_bounds(window)
                assert ok
                result.append(tuple(round(v) for v in (bounds.get_x(), bounds.get_y(), bounds.get_width(), bounds.get_height())))
            _, send = window.send_button.compute_bounds(window)
            _, terminal = window.terminal_button.compute_bounds(window)
            assert abs(send.get_x() + send.get_width() - terminal.get_x() - terminal.get_width()) < 1
            return result
        settle()
        baseline = geometry()
        # Real TextView editing must scroll both down and back to the cursor.
        window.input.grab_focus()
        window.input.emit('insert-at-cursor', ('A wrapped prompt with many words. ' * 8 + '\n') * 14)
        settle()
        input_adjustment = window.input_scroll.get_vadjustment()
        assert input_adjustment.get_value() > 0, 'Typing must follow the caret below the first page'
        caret = window.input.get_iter_location(window.input.get_buffer().get_iter_at_mark(
            window.input.get_buffer().get_insert()))
        def cursor_visible():
            caret = window.input.get_iter_location(window.input.get_buffer().get_iter_at_mark(
                window.input.get_buffer().get_insert()))
            visible = window.input.get_visible_rect()
            return visible.y <= caret.y and caret.y + caret.height <= visible.y + visible.height
        wait(cursor_visible)
        window.input.get_buffer().place_cursor(window.input.get_buffer().get_start_iter())
        settle()
        wait(cursor_visible)
        wait(lambda: input_adjustment.get_value() <= window.input.get_top_margin())
        window.input.get_buffer().set_text('')
        settle()
        assert geometry() == baseline
        assert not window.queue_area.get_visible(), 'An empty queue should not add controls'
        assert not window.spinner.get_visible(), 'Idle must not leave a static activity ring'
        assert window.popup_bounds[3] <= 740
        assert window.stop_button.get_next_sibling() == window.send_button
        assert window.terminal_button.get_next_sibling() is None, 'Terminal belongs at the footer right edge'
        assert not window.stop_button.get_visible()
        # Long names, different catalogs and unsupported efforts must not move
        # the controls, composer, panel edge or footer action.
        window.agent_select.set_selected(window.agent_ids.index("claude"))
        wait(lambda: "claude" not in window.catalog_pending)
        assert window.content.get_visible_child_name() == "empty", "No unstarted terminal above the composer"
        for model in ("opus", "haiku", ""):
            window.model_select.set_selected(window.model_values.index(model))
            for effort in range(len(window.effort_values)):
                window.effort_select.set_selected(effort)
                settle()
                assert geometry() == baseline, (model, effort, baseline, geometry())
            if model == "haiku":
                assert not window.effort_select.get_sensitive()
        window.model_select.set_selected(window.model_values.index("opus"))
        window.effort_select.set_selected(window.effort_values.index("max"))
        window.agent_select.set_selected(window.agent_ids.index("gemini"))
        settle()
        assert geometry() == baseline
        window.agent_select.set_selected(window.agent_ids.index("claude"))
        assert window.selection() == ("opus", "max"), "Agent switches must preserve unsent selections"
        window.model_select.set_selected(window.model_values.index(None))
        assert window.panels
        window.popup_key(None, Gdk.KEY_Escape, 0, 0)
        assert window.get_visible() and not window.panels, ('custom model dismissal', window.get_visible(), len(window.panels))
        assert window.selection() == ("opus", "max"), "Canceling a custom model preserves the previous selection"
        window.busy = True
        window.status.set_text("Very long running command " * 40)
        window.update_buttons()
        settle()
        assert geometry() == baseline, ("Long status text and Stop must not resize the panel", baseline, geometry())
        assert window.stop_button.get_visible() and window.stop_button.get_sensitive()
        window.busy = False
        window.update_buttons()
        assert not window.stop_button.get_visible() and not window.stop_button.get_sensitive()
        window.agent_select.set_selected(window.agent_ids.index("codex"))
        assert window.selection() == ("sample-model", "high")
        discover.assert_called_once()
        window.model_select.get_first_child().set_active(True)
        wait(lambda: any(isinstance(w, Gtk.Popover) and w.get_visible() for w in widgets(window.model_select)))
        window.popup_key(None, Gdk.KEY_Escape, 0, 0)
        assert window.get_visible(), "Escape closes the dropdown before the panel"
        replies = []
        class Client:
            def respond(self, *args): replies.append(args)
        window.client = Client()
        window.request_from_agent({"id": "denied", "method": "item/commandExecution/requestApproval",
                                   "params": {"command": "printf test", "availableDecisions": ["decline"]}})
        assert not any(isinstance(w, Gtk.Button) and w.get_label() == tr("Allow once") for w in widgets(window.panels[-1]))
        window.panels[-1].on_close()
        assert replies[-1][1] == {"decision": "decline"}
        # Out-of-order streaming messages must persist against their own IDs.
        for ident in ("a", "b"):
            window.event({"method": "item/agentMessage/delta", "params": {"itemId": ident, "delta": ident}})
        for ident in ("a", "b"):
            window.event({"method": "item/completed", "params": {"item": {"type": "agentMessage", "id": ident, "text": ident + " done"}}})
        assert window.message_entries["a"]["text"] == "a done"
        assert window.message_entries["b"]["text"] == "b done"
        # Streaming/final updates must follow the new layout, not yesterday's
        # adjustment range. The whole final line needs room above the composer.
        streamed_text = ('Earlier line of a long response.\n' * 40)
        window.event({'method': 'item/agentMessage/delta', 'params': {
            'itemId': 'scroll-bottom', 'delta': streamed_text}})
        settle()
        final_text = streamed_text + ('The final response can wrap onto additional lines. ' * 6) + '\nÚltima linha: gypq.'
        window.event({'method': 'item/completed', 'params': {'item': {
            'type': 'agentMessage', 'id': 'scroll-bottom', 'text': final_text}}})
        settle()
        adjustment = window.scroll.get_vadjustment()
        assert abs(adjustment.get_upper() - adjustment.get_page_size() - adjustment.get_value()) < 1, 'Final streamed line was left below the viewport'
        ok, last_line = window.cards['scroll-bottom'].compute_bounds(window.scroll)
        assert ok and last_line.get_y() + last_line.get_height() <= window.scroll.get_height() - 8, ('Last line needs bottom breathing room', last_line.get_y(), last_line.get_height(), window.scroll.get_height(), adjustment.get_value(), adjustment.get_upper(), adjustment.get_page_size())
        # Reading older messages must not be interrupted by a streaming update.
        adjustment.set_value(0)
        assert window.latest_button.get_visible()
        window.event({'method': 'item/agentMessage/delta', 'params': {'itemId': 'scroll-bottom', 'delta': '\nMore text'}})
        settle()
        assert adjustment.get_value() == 0 and not window.scroll.follow_tail
        window.latest_button.emit('clicked')
        assert window.scroll.follow_tail and not window.latest_button.get_visible()
        window.scroll.pull(-100)
        assert -28 <= window.transcript.offset < 0
        wait(lambda: window.scroll.tick is None)
        assert window.transcript.offset == 0
        # The first submission starts the backend, preserving the selected controls.
        window.client = None
        window.ready = False
        backend = client_constructor.return_value
        backend.models.return_value = [{"model": "sample-model", "displayName": "Sample model",
                                       "supportedReasoningEfforts": [{"reasoningEffort": "high"}]}]
        backend.start_thread.return_value = {"thread": {"id": "test-thread"}}
        backend.turn.return_value = {"turn": {"id": "test-turn"}}
        with patch("app.shutil.which", return_value="/usr/bin/codex"):
            assert window.submit("Test lazy startup")
        wait(lambda: window.turn_id == "test-turn")
        backend.start.assert_called_once()
        backend.set_thread_name.assert_called_once_with('test-thread', 'Settings Sync · Test lazy startup')
        assert json.loads(window.settings_file.read_text())['conversation_names']['codex'] == {
            'thread_id': 'test-thread', 'name': 'Settings Sync · Test lazy startup'}
        assert backend.turn.call_args.args[2:] == ("sample-model", "high")
        settle()
        first_indicator = window.spinner.indicator
        assert first_indicator is not None and first_indicator.get_spinning()
        window.set_visible(False)
        settle()
        assert window.spinner.indicator is None
        window.present()
        settle()
        assert window.spinner.indicator is not first_indicator and window.spinner.indicator.get_spinning()
        # Queued work waits for a completion; steering keeps the same turn.
        window.input.get_buffer().set_text('Run after the current response')
        assert window.composer_key(None, Gdk.KEY_Return, 0, 0)
        assert len(window.outbox.for_agent('codex')) == 1
        assert backend.turn.call_count == 1
        pending = window.outbox.for_agent('codex')[0]
        window.input.get_buffer().set_text('Do not overwrite this draft')
        assert window.queue_area.get_visible() and not window.panels
        assert window.queue_area.get_next_sibling() == window.input_area
        window.edit_queued(pending)
        assert pending in window.outbox.entries
        assert window.input.get_buffer().get_char_count() > 0
        window.input.get_buffer().set_text('')
        window.edit_queued(pending)
        assert pending not in window.outbox.entries and window.queue_paused
        assert window.input.get_buffer().get_text(*window.input.get_buffer().get_bounds(), False) == pending['text']
        assert not window.panels
        window.send(queued=True)
        window.queue_toggle.emit('clicked')
        assert not window.queue_paused and not window.panels
        window.input.get_buffer().set_text('Focus on the keyboard first')
        window.composer_key(None, Gdk.KEY_Return, 0, Gdk.ModifierType.CONTROL_MASK)
        wait(lambda: not window.delivery_pending)
        backend.steer.assert_called_once_with('test-thread', 'test-turn', 'Focus on the keyboard first')
        assert window.busy and backend.turn.call_count == 1
        assert len(window.outbox.for_agent('codex')) == 1
        # Push changes stays available while working: each queued message keeps
        # its own choice, which its row changes until it is sent.
        queued_entry = window.outbox.for_agent('codex')[0]
        assert window.publish.get_sensitive() and window.publish.get_tooltip_text()
        assert window.turn_publish is True and queued_entry['publish'] is True
        row_check = next(w for w in widgets(window.queue_list) if isinstance(w, Gtk.CheckButton))
        assert row_check.get_active() and row_check.get_sensitive()
        row_check.set_active(False)
        assert queued_entry['publish'] is False and window.publish.get_active()
        assert json.loads(window.outbox.path.read_text())[0]['publish'] is False
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        wait(lambda: not window.delivery_pending)
        assert window.busy and backend.turn.call_count == 2
        assert not window.outbox.for_agent('codex')
        assert 'Run after the current response' in backend.turn.call_args.args[1]
        assert 'Salvar no repositório está DESLIGADO' in backend.turn.call_args.args[1]
        assert window.turn_publish is False
        assert backend.set_thread_name.call_count == 1, 'Follow-ups must preserve the history name'
        direction = window.queue_message('Promote this queued message')
        next(w for w in widgets(window.queue_list) if isinstance(w, Gtk.Button) and
             w.get_tooltip_text() == tr('Direct now')).emit('clicked')
        wait(lambda: not window.delivery_pending)
        assert not window.outbox.for_agent('codex') and direction not in window.outbox.entries
        assert window.busy and backend.turn.call_count == 2, 'Promoting a queue item must steer without duplicating it'
        # Codex adds it to the running turn, which was told not to push.
        assert backend.steer.call_args.args[2] == 'Promote this queued message\n\n' + publication_note(True)
        window.event({"method": "turn/completed",
                      "params": {"threadId": "test-thread", "turn": {"status": "completed"}}})
        assert not window.busy
        # The idle row sends directly; long queues stay bounded and previews
        # remain one line even for multiline Markdown or very long messages.
        assert not window.spinner.get_visible()
        queued = [window.queue_message(f'Follow-up {n}\n' + 'Long preview ' * 70) for n in range(6)]
        settle()
        assert 0 < window.queue_scroll.get_height() <= 96
        for preview in (w for w in widgets(window.queue_list) if isinstance(w, Gtk.Label)):
            assert '\n' not in preview.get_text() and not preview.get_wrap()
        before = backend.turn.call_count
        next(w for w in widgets(window.queue_list) if isinstance(w, Gtk.Button) and
             w.get_tooltip_text() == tr('Send now')).emit('clicked')
        wait(lambda: not window.delivery_pending)
        assert backend.turn.call_count == before + 1 and queued[0] not in window.outbox.entries
        assert window.spinner.get_visible()
        window.queue_paused = True
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        for entry in queued[1:]:
            window.remove_queued(entry)
        assert not window.queue_area.get_visible()
        # A task that ends while the panel is hidden marks the bar icon until
        # the panel is shown again. A task seen ending, or stopped, is not marked.
        def finished():
            return json.loads(window.attention_file.read_text())["finished"]
        assert finished() == ""
        with patch.object(application, "quit"):
            for hide, turn, expected in [
                    (False, {'status': 'completed'}, ""),
                    (True, {'status': 'interrupted'}, ""),
                    (True, {'status': 'completed'}, "done"),
                    (True, {'status': 'completed', 'error': {'message': 'Sample failure'}}, "failed")]:
                window.present()
                assert finished() == ""
                assert window.submit('Finish a task')
                wait(lambda: not window.delivery_pending)
                if hide:
                    window.dismiss()
                window.event({'method': 'turn/completed', 'params': {'turn': turn}})
                assert not window.busy and finished() == expected, (turn, finished())
            window.note_finished("done")
            assert finished() == "failed", "A later success must not hide a failure"
            window.present()
        assert finished() == ""
        # A newer version on disk: closing ends the process at once instead of
        # keeping the old code warm, and Check now relaunches into Settings.
        with patch.object(application, "quit") as quit_app, patch("app.installed_version", return_value="99.0.0"):
            assert window.update_waiting()
            window.dismiss()
            quit_app.assert_called_once()
            quit_app.reset_mock()
            window.present()
            with patch.object(window.updater, "check", return_value={}), patch("app.subprocess.Popen") as popen:
                window.check_updates(force=True, restart=True)
                wait(lambda: popen.called)
                command = popen.call_args.args[0]
                assert command[4].endswith("launch.sh") and command[-1] == "--settings", command
                quit_app.assert_called_once()
            window.present()
        # Closing for the update closed the idle connection; later checks count closes.
        for closing in window.closing_clients:
            closing.join()
        backend.close.reset_mock()
        # Clipboard image signals use synthetic textures, never the user's clipboard.
        texture = Gdk.MemoryTexture.new(320, 180, Gdk.MemoryFormat.R8G8B8A8,
                                       GLib.Bytes.new(bytes([80, 140, 220, 255]) * (320 * 180)), 320 * 4)
        clipboard = Mock()
        clipboard.get_formats.return_value = Gdk.ContentFormats.new_for_gtype(Gdk.Texture)
        clipboard.read_texture_finish.return_value = texture
        clipboard.read_texture_async.side_effect = lambda _, callback: GLib.idle_add(callback, clipboard, None)
        with patch.object(window.input, 'get_clipboard', return_value=clipboard):
            assert window.composer_key(None, Gdk.KEY_v, 0, Gdk.ModifierType.CONTROL_MASK)
            assert window.image_pastes == 1 and not window.send_button.get_sensitive()
            before = backend.turn.call_count
            window.send()
            assert backend.turn.call_count == before, 'Never send while the image is still loading'
            wait(lambda: not window.image_pastes)
        assert len(window.draft_images) == 1 and window.image_strip.get_visible()
        image_path = window.draft_images[0]
        assert Path(image_path).stat().st_mode & 0o777 == 0o600
        assert any(isinstance(w, Gtk.Image) and w.get_paintable() for w in widgets(window.image_strip))
        settle()
        assert 0 < window.image_strip.get_height() <= 48
        assert round(window.popup_card.compute_bounds(window)[1].get_height()) == baseline[0][3]
        # An image-only request is durable, editable and sent as an image.
        window.send(queued=True)
        pending = window.outbox.for_agent('codex')[0]
        assert pending['images'] == [image_path] and not pending['text']
        assert not window.draft_images and not window.image_strip.get_visible()
        window.edit_queued(pending)
        assert window.draft_images == [image_path]
        window.send()
        wait(lambda: not window.delivery_pending)
        assert backend.turn.call_args.kwargs['images'] == [image_path]
        assert window.messages[-1]['images'] == [image_path]
        assert json.loads(window.session_file.read_text())[-1]['images'] == [image_path]
        assert not window.draft_images
        window.draft_images = [image_path]
        window.update_images()
        window.send(immediate=True)
        wait(lambda: not window.delivery_pending)
        assert backend.steer.call_args.kwargs['images'] == [image_path]
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        # Missing attachments must leave the draft available for correction.
        window.draft_images = [str(Path(temp) / 'missing.png')]
        window.send()
        assert window.draft_images and not window.busy
        window.remove_image(window.draft_images[0])
        assert not window.image_strip.get_visible()
        # Markdown remains source-backed while the UI uses native tables,
        # selectable inline markup and links. Raw HTML is never executed.
        markdown = ('## Choices\n\n**Bold** and *italic*, ~~old~~, `x < y`, '
                    '[Docs](https://example.com?a=1&b=2) and <b>HTML</b><br>Next.\n\n'
                    '| Option | Result |\n| --- | --- |\n'
                    '| `~/Desktop` | **Visible** directory |\n'
                    '| Hidden | A longer description that wraps within the cell. |\n\n'
                    '- [x] Done\n- [ ] Pending\n\n> A quote\n\n'
                    '```html\n<script>alert(1)</script>\n```')
        body = window.add_message(tr('Agent'), markdown, 'markdown-fixture')
        settle()
        assert body.get_text() == markdown
        cells = [w for w in widgets(body) if isinstance(w, Gtk.Label) and w.has_css_class('markdown-cell')]
        assert len(cells) == 6 and cells[2].get_text() == '~/Desktop'
        assert '<b>Visible</b>' in cells[3].get_label()
        links = [w for w in widgets(body) if isinstance(w, Gtk.Label) and '<a href=' in w.get_label()]
        assert links and 'https://example.com?a=1&amp;b=2' in links[0].get_label()
        assert any(w.get_text() == '<script>alert(1)</script>' for w in widgets(body) if isinstance(w, Gtk.Label))
        _, table_bounds = cells[0].get_parent().compute_bounds(window.popup_card)
        assert table_bounds.get_x() + table_bounds.get_width() < window.popup_card.get_width()
        from message_view import TableView
        table = next(w for w in widgets(body) if isinstance(w, TableView))
        def compact_table(view):
            grid = view.grid
            bottom = max(w.compute_bounds(view)[1].get_y() + w.compute_bounds(view)[1].get_height()
                         for w in widgets(grid) if isinstance(w, Gtk.Label))
            assert abs(view.get_height() - bottom) < 4, ('Blank space below table', view.get_height(), bottom)
        compact_table(table)
        # Wrapping and horizontal overflow must both remain inside the panel.
        wide = window.add_message(tr('Agent'), '| ' + ' | '.join(['Column'] * 12) + ' |\n| ' +
                                  ' | '.join(['---'] * 12) + ' |\n| ' +
                                  ' | '.join(['Long cell description'] * 12) + ' |')
        settle()
        wide_table = next(w for w in widgets(wide) if isinstance(w, TableView))
        compact_table(wide_table)
        horizontal = wide_table.scroll.get_hadjustment()
        assert horizontal.get_upper() > horizontal.get_page_size()
        assert round(window.popup_card.compute_bounds(window)[1].get_width()) == baseline[0][2]
        # Streaming must append to raw Markdown rather than already rendered text.
        window.add_message(tr('Agent'), '**Hel', 'markdown-stream')
        window.event({'method': 'item/agentMessage/delta', 'params': {'itemId': 'markdown-stream', 'delta': 'lo**'}})
        assert window.cards['markdown-stream'].get_text() == '**Hello**'
        assert window.cards['markdown-stream'].get_first_child().get_label() == '<b>Hello</b>'
        # Only completed, current agent choices are actionable. A click directs
        # the existing turn, bypasses the queue and leaves the composer alone.
        assert window.submit('Offer inline options')
        wait(lambda: not window.delivery_pending)
        choice_text = 'Qual opção você prefere?\n\n1. **Azul** — manter a configuração.\n2. Verde'
        window.event({'method': 'item/agentMessage/delta', 'params': {'itemId': 'inline', 'delta': choice_text}})
        body = window.cards['inline']
        assert not body.choice_buttons, 'Streaming options must not submit incomplete answers'
        window.event({'method': 'item/completed', 'params': {'item': {
            'id': 'inline', 'type': 'agentMessage', 'text': choice_text}}})
        assert len(body.choice_buttons) == 2 and body.choice_buttons[0].get_sensitive()
        window.input.get_buffer().set_text('Preserve this draft')
        queued = window.queue_message('A later task')
        window.queue_paused = True
        before = backend.steer.call_count
        body.choice_buttons[0].emit('clicked')
        body.choice_buttons[1].emit('clicked')
        wait(lambda: not window.delivery_pending)
        assert backend.steer.call_count == before + 1
        backend.steer.assert_called_with('test-thread', 'test-turn',
                                         'Qual opção você prefere?\nAzul — manter a configuração.')
        assert window.busy and window.outbox.for_agent('codex') == [queued]
        assert window.input.get_buffer().get_text(*window.input.get_buffer().get_bounds(), False) == 'Preserve this draft'
        assert not any(b.get_sensitive() for b in body.choice_buttons)
        assert window.message_entries['inline']['choices_answered']
        assert window.message_entries['inline']['publish'] is bool(window.turn_publish)
        assert any(m.get('choices_answered') for m in json.loads(window.session_file.read_text()))
        window.remove_queued(queued)
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        window.input.get_buffer().set_text('')
        # Idle answers start a new turn in the existing thread; old messages,
        # user-authored lists and structured permission requests cannot redirect.
        old = window.add_message(tr('Agent'), choice_text, 'old-choice')
        idle = window.add_message(tr('Agent'), 'Which color?\n\n- Blue\n- Green', 'idle-choice')
        assert not old.choice_buttons[0].get_sensitive()
        before = backend.turn.call_count
        old.choice_buttons[0].emit('clicked')
        assert backend.turn.call_count == before
        window.request_from_agent({'id': 'block-choice', 'method': 'item/commandExecution/requestApproval',
                                   'params': {'command': 'test', 'availableDecisions': ['decline']}})
        assert not idle.choice_buttons[0].get_sensitive()
        window.panels[-1].on_close()
        # The answer opens a new turn with the asking turn's Push changes
        # choice, not with what the switch now says for queued messages.
        asked_publish = window.message_entries['idle-choice']['publish']
        window.publish.set_active(not asked_publish)
        idle.choice_buttons[1].emit('clicked')
        wait(lambda: not window.delivery_pending)
        assert backend.turn.call_count == before + 1 and 'Which color?\nGreen' in backend.turn.call_args.args[1]
        assert window.turn_publish is asked_publish
        window.publish.set_active(asked_publish)
        assert not window.outbox.for_agent('codex')
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        assert not window.add_message(tr('You'), choice_text).choice_buttons
        # Native questions do not depend on selection words in the prose. Use
        # the reported diagnostic wording, then exercise Codex's resolution event.
        native_question = {'id': 'native-question', 'method': 'item/tool/requestUserInput', 'params': {
            'threadId': 'test-thread', 'turnId': 'test-turn', 'itemId': 'diagnostic',
            'questions': [{'id': 'appearance', 'header': 'Appearance',
                           'question': 'What does the stuck icon look like in the ChatGPT tab?',
                           'options': [{'label': text, 'description': ''} for text in (
                               'Firefox’s usual page-loading spinner',
                               'A special ChatGPT animation or changing logo', 'I’m not sure')]}]}}
        window.event(native_question)
        panel = window.question_windows['native-question']
        options = [w for w in widgets(panel) if isinstance(w, Gtk.CheckButton)]
        assert len(options) == 3 and all(w.get_sensitive() for w in options)
        assert window.attention_waiting
        options[0].set_active(True)
        before = backend.respond.call_count
        next(w for w in widgets(panel) if isinstance(w, Gtk.Button) and w.get_label() == tr('Reply')).emit('clicked')
        backend.respond.assert_called_with('native-question', {
            'answers': {'appearance': {'answers': ['Firefox’s usual page-loading spinner']}}}, None)
        assert backend.respond.call_count == before + 1
        resolved = {'method': 'serverRequest/resolved', 'params': {
            'threadId': 'test-thread', 'requestId': 'native-question'}}
        window.event(resolved)
        assert not window.question_windows and not window.attention_waiting
        # Cancellation before an answer also closes the panel; repeated events
        # cannot send an answer on the user's behalf or clear another thread.
        window.event(native_question)
        window.event({'method': 'serverRequest/resolved', 'params': {
            'threadId': 'another-thread', 'requestId': 'native-question'}})
        assert window.question_windows
        window.event(resolved)
        window.event(resolved)
        assert not window.question_windows and not window.attention_waiting
        assert backend.respond.call_count == before + 1
        # GPT-6.3-Astra asks through Codex's request_user_input_async: the question
        # arrives as an agent message carrying `questions`, and the turn may end
        # before the user answers. The same selectable form opens, and stays open.
        def async_item(identifier, questions):
            return {'method': 'item/completed', 'params': {'threadId': window.thread_id, 'item': {
                'type': 'agentMessage', 'id': identifier, 'delivery': 'async', 'phase': 'final_answer',
                'questions': questions, 'text': '\n\n'.join(
                    '\n'.join([q['title'], *('- ' + o for o in q.get('options') or [])]) for q in questions)}}}
        window.queue_paused = False
        assert window.submit('Ask without waiting')
        wait(lambda: not window.delivery_pending)
        queued = window.queue_message('After the question')
        turns, steers, answers = backend.turn.call_count, backend.steer.call_count, backend.respond.call_count
        window.event(async_item('ask-1', [{'title': 'Qual tema você quer usar?', 'options': ['Escuro', 'Claro']},
                                          {'title': 'Algo mais?'}]))
        assert window.messages[-1]['text'].startswith('Qual tema você quer usar?\n- Escuro')
        panel = window.question_windows['async:ask-1']
        options = [w for w in widgets(panel) if isinstance(w, Gtk.CheckButton)]
        assert [w.get_label() for w in options] == ['Escuro', 'Claro']
        assert options[0].get_active(), 'Codex tells the model its first option is preselected'
        assert window.attention_waiting and json.loads(window.attention_file.read_text())['waiting']
        reply = next(w for w in widgets(panel) if isinstance(w, Gtk.Button) and w.get_label() == tr('Reply'))
        reply.emit('clicked')
        assert 'async:ask-1' in window.question_windows, 'The free-text question still needs an answer'
        window.event(async_item('ask-1', [{'title': 'Repeated', 'options': ['A']}]))
        assert list(window.question_windows) == ['async:ask-1']
        # The turn that asked ends: the question stays, and the queue waits for it.
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        assert not window.busy and window.question_windows['async:ask-1'] is panel
        assert window.attention_waiting and window.status.get_text() == tr('Waiting for your reply')
        assert backend.turn.call_count == turns and window.outbox.for_agent('codex') == [queued]
        # Turning Push changes on for queued messages must not let the answer
        # publish: it keeps the choice of the turn that asked.
        asked_publish = bool(window.turn_publish)
        window.publish.set_active(not asked_publish)
        options[1].set_active(True)
        [w for w in widgets(panel) if isinstance(w, Gtk.Entry)][1].set_text('Só isso')
        reply.emit('clicked')
        wait(lambda: not window.delivery_pending)
        assert not window.question_windows and not window.attention_waiting and window.busy
        assert window.turn_publish is asked_publish
        window.publish.set_active(asked_publish)
        assert backend.turn.call_count == turns + 1 and backend.respond.call_count == answers
        assert ('> Qual tema você quer usar?\n\nClaro\n\n> Algo mais?\n\nSó isso'
                in backend.turn.call_args.args[1])
        assert window.messages[-1]['role'] == tr('You') and window.messages[-1]['text'].endswith('Só isso')
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        wait(lambda: not window.delivery_pending)
        assert backend.turn.call_count == turns + 2 and 'After the question' in backend.turn.call_args.args[1]
        # Asked while still working: the answer joins the running turn.
        window.event(async_item('ask-2', [{'title': 'Continuar?', 'options': ['Sim', 'Não']}]))
        panel = window.question_windows['async:ask-2']
        next(w for w in widgets(panel) if isinstance(w, Gtk.Button) and w.get_label() == tr('Reply')).emit('clicked')
        wait(lambda: not window.delivery_pending)
        assert backend.steer.call_count == steers + 1 and not window.question_windows
        assert backend.steer.call_args.args[:3] == ('test-thread', 'test-turn', '> Continuar?\n\nSim')
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        # Closing the form sends nothing; the question stays in the conversation.
        window.event(async_item('ask-3', [{'title': 'Qual pasta?', 'options': ['A', 'B']}]))
        turns = backend.turn.call_count
        window.question_windows['async:ask-3'].on_close()
        assert not window.question_windows and not window.attention_waiting
        assert backend.turn.call_count == turns and window.messages[-1]['text'].startswith('Qual pasta?')
        # A local-only message steered into a task that may push withdraws that
        # consent: a later question may be about it, so its answer stays local
        # even when the switch is on.
        switch_before = window.publish.get_active()
        window.publish.set_active(True)
        assert window.submit('Push this task')
        wait(lambda: not window.delivery_pending)
        assert window.turn_publish is True and window.turn_consent is True
        assert window.steer('Keep this part local', publish=False)
        wait(lambda: not window.delivery_pending)
        assert window.turn_publish is True and window.turn_consent is False
        window.event(async_item('ask-4', [{'title': 'Aplicar aqui?', 'options': ['Sim', 'Não']}]))
        window.add_message(tr('Agent'), 'Which file?\n\n- One\n- Two', 'mixed-choice')
        assert window.message_entries['mixed-choice']['publish'] is False
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        assert not window.busy and window.publish.get_active()
        turns = backend.turn.call_count
        panel = window.question_windows['async:ask-4']
        next(w for w in widgets(panel) if isinstance(w, Gtk.Button) and w.get_label() == tr('Reply')).emit('clicked')
        wait(lambda: not window.delivery_pending)
        assert backend.turn.call_count == turns + 1 and '> Aplicar aqui?\n\nSim' in backend.turn.call_args.args[1]
        assert window.turn_publish is False and window.turn_consent is False
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        window.publish.set_active(switch_before)
        # A rejected/unknown steering delivery must not mark the active turn idle.
        assert window.submit('Keep working after a failed steer')
        wait(lambda: not window.delivery_pending)
        backend.steer.side_effect = RuntimeError('Simulated steering timeout')
        uncertain = window.add_message(tr('Agent'), 'Which option?\n\n- First\n- Second')
        uncertain.choice_buttons[0].emit('clicked')
        wait(lambda: not window.delivery_pending)
        assert window.busy and window.queue_paused
        kept = window.outbox.for_agent('codex')[0]
        assert kept['state'] == 'uncertain'
        assert kept['text'] == 'Which option?\nFirst' and not uncertain.choice_buttons[0].get_sensitive()
        window.remove_queued(kept)
        backend.steer.side_effect = None
        window.queue_message('Keep this after stopping')
        window.stop()
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'interrupted'}}})
        assert not window.busy and window.queue_paused
        assert len(window.outbox.for_agent('codex')) == 1
        window.remove_queued(window.outbox.for_agent('codex')[0])
        # A completion can reach GTK before the worker receives turn/start's ACK.
        # Do not start another request until that first ACK is handled.
        release_start = threading.Event()
        def slow_ack(*_):
            release_start.wait(5)
            return {'turn': {'id': 'fast-turn'}}
        backend.turn.side_effect = slow_ack
        window.queue_paused = False
        calls_before = backend.turn.call_count
        assert window.submit('Response before acknowledgement')
        wait(lambda: backend.turn.call_count == calls_before + 1)
        window.queue_message('After the fast response')
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        assert not window.busy and window.delivery_pending
        assert backend.turn.call_count == calls_before + 1
        release_start.set()
        wait(lambda: backend.turn.call_count == calls_before + 2 and not window.delivery_pending)
        assert window.busy and not window.outbox.for_agent('codex')
        backend.turn.side_effect = None
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        # A failed connection must close its backend and allow a fresh attempt.
        window.client = None
        window.ready = False
        backend.start.side_effect = RuntimeError("Test connection failure")
        with patch("app.shutil.which", return_value="/usr/bin/codex"):
            assert window.submit("Test failure cleanup")
        wait(lambda: not window.busy)
        assert window.client is None
        assert not window.thread_loaded
        backend.close.assert_called_once()
        # Exercise the native Claude protocol through the actual GTK questions.
        clients = []
        def fake_claude(event, **kwargs):
            client = ClaudeClient(event, **kwargs, command=[sys.executable, str(Path(__file__).with_name("fake_claude.py"))])
            clients.append(client)
            return client
        window.agent_select.set_selected(window.agent_ids.index("claude"))
        window.model_select.set_selected(window.model_values.index("opus"))
        # Permission choices belong to the selected agent, persist to disk and
        # must reach both a new Claude process and the terminal resume path.
        window.settings['permissions'] = 'read'
        window.setup()
        labels = [w.get_text() for w in widgets(window.setup_panel) if isinstance(w, Gtk.Label)]
        assert tr('Claude permissions') in labels and tr('Codex permissions') not in labels
        permission_select = next(w for w in widgets(window.setup_panel) if isinstance(w, Gtk.DropDown))
        permission_select.set_selected(1)
        next(w for w in widgets(window.setup_panel) if isinstance(w, Gtk.Button) and
             w.get_label() == tr('Use repository')).emit('clicked')
        saved = json.loads(window.settings_file.read_text())
        assert saved['claude_permissions'] == 'default' and saved['permissions'] == 'read'
        with patch("app.ClaudeClient", side_effect=fake_claude):
            assert window.submit("Ask a structured question")
            wait(lambda: bool(window.question_windows))
            assert clients[-1].permission_mode == 'default'
            assert window.busy and window.attention_waiting
            assert json.loads(window.attention_file.read_text())["waiting"]
            assert not window.spinner.get_spinning()
            session_id = window.thread_id
            assert session_id != "test-thread"
            # A companion terminal is available during a request; settings remain
            # inspectable, while changes cannot affect the running conversation.
            with patch("app.terminal") as terminal:
                window.open_terminal()
                terminal.assert_called_once_with([os.environ.get("SHELL", "/bin/bash")])
            window.setup()
            assert all(not w.get_sensitive() for w in widgets(window.setup_panel) if isinstance(w, Gtk.Entry))
            review = next(w for w in widgets(window.setup_panel)
                          if isinstance(w, Gtk.Button) and w.get_label() == tr('Review existing customizations'))
            assert not review.get_sensitive()
            window.setup_panel.on_close()
            with patch.object(application, "quit") as quit_app:
                window.dismiss()
                assert window.attention_waiting
                quit_app.assert_not_called()
                window.present()
            question = window.question_windows["question"]
            reply = next(w for w in widgets(question) if isinstance(w, Gtk.Button) and w.get_label() == tr("Reply"))
            reply.emit("clicked")
            assert window.question_windows, "Empty answers must not dismiss the question"
            choices = {w.get_label(): w for w in widgets(question) if isinstance(w, Gtk.CheckButton)}
            entries = [w for w in widgets(question) if isinstance(w, Gtk.Entry)]
            choices["Green"].set_active(True)
            entries[0].set_text("Custom")
            assert not choices["Green"].get_active()
            choices["Blue"].set_active(True)
            assert not entries[0].get_text()
            choices["One"].set_active(True)
            choices["Two"].set_active(True)
            reply.emit("clicked")
            wait(lambda: not window.busy)
            assert not window.question_windows and not window.attention_waiting
            assert not json.loads(window.attention_file.read_text())["waiting"]
            response = json.loads(window.messages[-1]["text"])
            assert response["updatedInput"]["answers"] == {"Which color?": "Blue", "Which extras?": "One, Two"}
            assert window.submit('Show inline alternatives')
            wait(lambda: window.reply_body and window.reply_body.choice_buttons and not window.delivery_pending)
            inline_body = window.reply_body
            old_turn, old_pid = window.turn_id, window.client.process.pid
            queued = window.queue_message('After choosing a color')
            window.queue_paused = True
            # An answer belongs to the task that asked, whatever the box now says.
            asked_publish = window.turn_publish
            window.publish.set_active(not asked_publish)
            inline_body.choice_buttons[0].emit('clicked')
            inline_body.choice_buttons[1].emit('clicked')
            wait(lambda: not window.busy and not window.delivery_pending)
            assert window.turn_publish is asked_publish
            window.publish.set_active(asked_publish)
            assert window.client.process.pid == old_pid and window.thread_id == session_id
            assert window.messages[-1]['text'] == 'Received inline answer'
            assert window.outbox.for_agent('claude') == [queued]
            assert not inline_body.choice_buttons[0].get_sensitive()
            window.remove_queued(queued)
            previous_client = window.client
            window.setup()
            permission_select = next(w for w in widgets(window.setup_panel) if isinstance(w, Gtk.DropDown))
            permission_select.set_selected(3)
            next(w for w in widgets(window.setup_panel) if isinstance(w, Gtk.Button) and
                 w.get_label() == tr('Use repository')).emit('clicked')
            assert window.submit('Task to redirect')
            wait(lambda: bool(window.question_windows) and not window.delivery_pending)
            assert window.client is not previous_client and window.client.permission_mode == 'plan'
            assert window.thread_id == session_id
            assert window.settings['permissions'] == 'read'
            old_turn, old_pid = window.turn_id, window.client.process.pid
            window.queue_message('Later follow-up')
            assert window.steer('New direction in the same conversation', images=[image_path])
            wait(lambda: window.turn_id and window.turn_id != old_turn and
                 bool(window.question_windows) and not window.delivery_pending)
            assert window.client.process.pid == old_pid and window.thread_id == session_id
            assert [entry['text'] for entry in window.outbox.for_agent('claude')] == ['Later follow-up']
            assert next(m for m in reversed(window.messages) if m['role'] == tr('You'))['images'] == [image_path]
            window.stop()
            wait(lambda: not window.busy)
            assert window.queue_paused and len(window.outbox.for_agent('claude')) == 1
            window.remove_queued(window.outbox.for_agent('claude')[0])
            with patch('app.terminal') as terminal:
                window.resume_in_terminal()
                terminal.assert_called_once_with([window.executables['claude'], '--permission-mode', 'plan',
                                                  '--resume=' + session_id])
            window.present()
            window.agent_select.set_selected(window.agent_ids.index("codex"))
            assert window.thread_id == "test-thread"
            window.agent_select.set_selected(window.agent_ids.index("claude"))
            assert window.thread_id == session_id
            assert window.submit("Test cancellation after resuming")
            wait(lambda: bool(window.question_windows))
            assert clients[-1].session_id == session_id
            window.stop()
            wait(lambda: not window.busy)
            assert not window.question_windows and not window.attention_waiting
            assert window.submit("Test disconnect cleanup")
            wait(lambda: bool(window.question_windows) or not window.busy)
            assert window.question_windows, window.messages[-2:]
            clients[-1].process.terminate()
            wait(lambda: window.client is None)
            assert not window.busy and not window.attention_waiting
        window.close_client()
        # Every external adapter can keep and copy follow-ups while its PTY runs.
        # Copying must never inject Enter, text, or permission answers into a PTY.
        terminal_placeholder = Gtk.Box()
        window.content.add_named(terminal_placeholder, 'terminal')
        for agent in AGENTS.keys() - {'codex', 'claude'}:
            window.executables[agent] = sys.executable
            window.agent_select.set_selected(window.agent_ids.index(agent))
            secret = "PRIVATE-REQUEST-" + agent + "\n' $(never-run) ç --option"
            window.vte = Mock()
            with patch('app.Vte', Mock()):
                assert window.launch_external(secret)
            launch = window.vte.spawn_async.call_args.kwargs
            assert not any(secret in arg or 'PRIVATE-REQUEST-' in arg for arg in launch['argv'] + launch['envv'])
            assert '--prompt' not in launch['argv'] and '--message' not in launch['argv']
            launch['callback'](window.vte, 12345, None)
            assert window.external_prompt_area.get_visible()
            with patch.object(window, 'copy_to_terminal') as copy:
                window.copy_request_button.emit('clicked')
                copy.assert_called_once_with(secret)
            window.vte.feed_child.assert_not_called()
            window.terminal_pid = None
            launch['callback'](window.vte, -1, RuntimeError('Fixture VTE failure'))
            assert not window.busy and window.external_prompt == secret
            with patch.object(window, 'ensure_vte', return_value=False), patch('app.terminal') as terminal:
                assert window.launch_external(secret)
                assert not any('PRIVATE-REQUEST-' in arg for arg in terminal.call_args.args[0])
                assert window.external_prompt == secret
            with patch.object(window, 'ensure_vte', return_value=False), patch('app.terminal', side_effect=OSError('Launch failed')):
                assert not window.launch_external(secret)
                assert not window.busy
            window.terminal_pid = 12345
            window.vte = Mock()
            window.update_buttons()
            assert window.input_area.get_sensitive() and window.send_button.get_sensitive()
            window.input.get_buffer().set_text('External follow-up\nwith another line')
            window.send(immediate=True)
            assert len(window.outbox.for_agent(agent)) == 1
            window.vte.feed_child.assert_not_called()
            window.vte.paste_text.assert_not_called()
            assert window.popup_key(None, Gdk.KEY_Escape, 0, 0) is False
            window.terminal_pid = None
            window.remove_queued(window.outbox.for_agent(agent)[0])
            window.vte = None
        window.content.remove(terminal_placeholder)
        if window.ensure_vte():
            window.agent_select.set_selected(window.agent_ids.index("claude"))
            with patch("app.external_command", return_value=[sys.executable, "-c", "import time; print('terminal-ok',flush=True); time.sleep(.4)"]), patch("app.shutil.which", return_value=sys.executable):
                window.launch_external("test")
                wait(lambda: window.terminal_pid is not None)
                assert window.stop_button.get_visible()
                # Sync only reads the repository, so it stays available; Apply waits.
                assert window.sync_button.get_sensitive() and not window.features_page.apply_button.get_sensitive()
                wait(lambda: window.terminal_pid is None)
                assert window.send_button.get_sensitive()
        window.client = None
        window.agent_select.set_selected(window.agent_ids.index('codex'))
        saved_messages = list(window.messages)
        window.new_chat()
        history = [record for record in window.history.entries() if record['name'] == 'Settings Sync · Test lazy startup' and record['agent'] == 'codex']
        assert len(history) == 1 and history[0]['messages'] == saved_messages
        assert 'codex' not in window.settings['conversation_names']
        # A CLI without naming support must still receive the task, and the
        # local archive retains a useful name. Resuming never overwrites names.
        backend.start.side_effect = None
        backend.set_thread_name.side_effect = RpcError('Naming unavailable')
        assert window.submit('Ajustar áudio')
        wait(lambda: not window.delivery_pending)
        assert window.busy and 'Ajustar áudio' in backend.turn.call_args.args[1]
        assert workflow_text() in backend.turn.call_args.args[1], 'A new session receives the whole procedure'
        assert 'Contexto local observado' in backend.turn.call_args.args[1], 'and the local context'
        assert any(m['text'] == tr('Could not set the conversation name in the agent history. Your request will continue.')
                   for m in window.messages)
        # Codex reports running totals; the status line shows the turn's share read from the cache.
        window.event({'method': 'thread/tokenUsage/updated', 'params': {'tokenUsage': {
            'total': {'inputTokens': 40000, 'cachedInputTokens': 30000, 'outputTokens': 900},
            'last': {'inputTokens': 20000, 'cachedInputTokens': 15000, 'outputTokens': 500}}}})
        window.event({'method': 'item/autoApprovalReview/started', 'params': {}})
        window.event({'method': 'thread/tokenUsage/updated', 'params': {'tokenUsage': {
            'total': {'inputTokens': 62000, 'cachedInputTokens': 51000, 'outputTokens': 1300},
            'last': {'inputTokens': 22000, 'cachedInputTokens': 21000, 'outputTokens': 400}}}})
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        share, detail = usage.summary({'input': 42000, 'cached': 36000, 'output': 900, 'reviews': 1})
        assert window.status.get_text() == tr('Done') + ' · ' + share and window.status.get_tooltip_text() == detail
        activity = read_json(repository_state(window.locations, window.settings['repository']) / 'activity.json', [])
        assert activity[-1]['usage'] == {'input': 42000, 'cached': 36000, 'output': 900, 'reviews': 1}
        names_before = backend.set_thread_name.call_count
        window.thread_loaded = False
        assert window.submit('Continue the same conversation')
        wait(lambda: not window.delivery_pending)
        assert backend.set_thread_name.call_count == names_before
        # The session already has the procedure; another copy would only add to its context.
        resumed_prompt = backend.turn.call_args.args[1]
        assert workflow_text() not in resumed_prompt and 'plugin/WORKFLOW.md' in resumed_prompt
        assert 'Continue the same conversation' in resumed_prompt
        assert window.status.get_tooltip_text() is None, 'A new turn clears the previous counts'
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        assert window.status.get_text() == tr('Done'), 'A turn without reports shows no share'
        # The earlier failure changed the scenario once; now the session is up to date.
        window.thread_loaded = False
        assert window.submit('And one more change')
        wait(lambda: not window.delivery_pending)
        steady = backend.turn.call_args.args[1]
        assert 'Contexto local observado' not in steady and 'o mesmo informado antes' in steady
        assert 'And one more change' in steady and window.settings['repository'] in steady
        assert 'request_user_input (Codex)' in steady, 'The question tool reminder goes with every request'
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        # A summarized conversation may have lost both, so the next request carries them again.
        window.event({'method': 'item/completed', 'params': {'item': {'type': 'contextCompaction', 'id': 'compact'}}})
        assert window.thread_id not in window.prompt_sessions and window.thread_id not in window.workflow_sessions
        window.thread_loaded = False
        assert window.submit('After the summary')
        wait(lambda: not window.delivery_pending)
        assert workflow_text() in backend.turn.call_args.args[1]
        assert 'Contexto local observado' in backend.turn.call_args.args[1]
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        backend.set_thread_name.side_effect = None
        # History switches local drafts, queues, repository and native session
        # together. Merely opening a conversation never starts a model turn.
        first_key, first_thread = window.history_id, window.thread_id
        first_repo = window.settings['repository']
        window.input.get_buffer().set_text('Keep my unsent draft')
        window.draft_images = [image_path]
        window.update_images()
        waiting = window.queue_message('Waiting in the first conversation', images=[image_path])
        window.show_history()
        assert window.history_panel in window.panels
        search = next(w for w in widgets(window.history_panel) if isinstance(w, Gtk.SearchEntry))
        search.set_text('no such conversation fixture')
        wait(lambda: any(isinstance(w, Gtk.Label) and w.get_text() == tr('No conversations found.')
                         for w in widgets(window.history_panel)))
        window.history_panel.destroy()
        window.new_chat()
        assert not window.input.get_buffer().get_char_count() and not window.draft_images
        assert waiting in window.outbox.entries and not window.current_queue()
        window.settings.update(repository='https://github.com/sample/other', branch='different')
        backend.start_thread.return_value = {'thread': {'id': 'second-thread'}}
        assert window.submit('A second conversation')
        wait(lambda: not window.delivery_pending)
        second_key = window.history_id
        assert not window.open_conversation(first_key), 'Never switch a running task'
        assert window.history_id == second_key
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        window.input.get_buffer().set_text('Second conversation draft')
        before = backend.turn.call_count
        assert window.open_conversation(first_key)
        assert backend.turn.call_count == before and not window.thread_loaded
        assert window.thread_id == first_thread and window.settings['repository'] == first_repo
        assert window.input.get_buffer().get_text(*window.input.get_buffer().get_bounds(), False) == 'Keep my unsent draft'
        assert window.draft_images == [image_path] and window.current_queue() == [waiting]
        assert window.queue_paused, 'Switching conversations must never dispatch queued work'
        backend.start_thread.return_value = {'thread': {'id': first_thread}}
        assert window.submit('Resume original session')
        wait(lambda: not window.delivery_pending)
        assert backend.start_thread.call_args.args[2] == first_thread
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        assert window.open_conversation(second_key)
        assert window.thread_id == 'second-thread' and window.settings['branch'] == 'different'
        assert window.input.get_buffer().get_text(*window.input.get_buffer().get_bounds(), False) == 'Second conversation draft'
        assert not window.current_queue()
        # An archive made before session metadata existed still opens, clearly
        # continues from its transcript and does not guess an old session ID.
        legacy_key = '20260101-120000-codex-legacy-deadbeef.json'
        private_write(window.history.directory / legacy_key, [
            {'role': 'You', 'text': 'Use the blue theme'}, {'role': 'Agent', 'text': 'Blue is configured.'}])
        assert window.open_conversation(legacy_key)
        assert window.thread_id is None and window.replay_context
        assert 'Blue is configured.' in window.messages[-1]['text']
        assert window.submit('Now change the font')
        wait(lambda: not window.delivery_pending)
        assert backend.start_thread.call_args.args[2] is None
        assert 'Blue is configured.' in backend.turn.call_args.args[1]
        assert 'Now change the font' in backend.turn.call_args.args[1]
        assert not window.replay_context
        window.event({'method': 'item/completed', 'params': {'item': {
            'type': 'agentMessage', 'id': 'font-reply', 'text': 'The font is now bigger.'}}})
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        # Another agent continues the same conversation. Its queue and draft go
        # with it, and switching back before saying anything leaves no trace.
        conversation, codex_thread = window.history_id, window.thread_id
        assert codex_thread
        window.input.get_buffer().set_text('Draft that moves along')
        moving = window.queue_message('Queued before switching')
        window.agent_select.set_selected(window.agent_ids.index('claude'))
        assert window.history_id == conversation and window.thread_id is None
        assert window.content.get_visible_child_name() == 'chat'
        assert window.messages[-1]['role'] == SWITCH_ROLE
        assert window.transcript.get_last_child().get_text() == tr('Continuing with {agent}', agent='Claude Code').upper()
        assert window.input.get_buffer().get_text(*window.input.get_buffer().get_bounds(), False) == 'Draft that moves along'
        assert window.current_queue() == [moving] and moving['agent'] == 'claude' and window.queue_paused
        assert [m['text'] for m in window.replay_context][-2:] == ['Now change the font', 'The font is now bigger.']
        window.agent_select.set_selected(window.agent_ids.index('codex'))
        assert window.thread_id == codex_thread and not window.replay_context
        assert window.messages[-1]['text'] == 'The font is now bigger.'
        assert moving['agent'] == 'codex' and moving['thread_id'] == codex_thread
        window.remove_queued(moving)
        window.input.get_buffer().set_text('')
        # Claude joins with the transcript so far, in a new session named after the conversation.
        window.agent_select.set_selected(window.agent_ids.index('claude'))
        title = window.conversation_title()
        sent, commands = [], []
        def recording_claude(event, **kwargs):
            client = fake_claude(event, **kwargs)
            commands.append(kwargs)
            deliver = client.send
            client.send = lambda payload: (sent.append(payload), deliver(payload))[1]
            return client
        with patch('app.ClaudeClient', side_effect=recording_claude):
            assert window.submit('CONTINUE-IN-CLAUDE with a darker color')
            wait(lambda: not window.busy and not window.delivery_pending)
        prompt = next(p for p in sent if p.get('type') == 'user')['message']['content']
        assert 'Blue is configured.' in prompt and 'The font is now bigger.' in prompt
        assert 'since your last turn' not in prompt and prompt.index('The font is now bigger.') < prompt.index('CONTINUE-IN-CLAUDE')
        assert workflow_text() not in prompt and 'plugin/WORKFLOW.md' in prompt, "Claude's new session reads it in its system prompt"
        assert commands[-1]['system_prompt_file'] == ROOT / 'plugin/WORKFLOW.md'
        assert window.workflow_sessions[window.thread_id] == workflow_digest(workflow_text())
        assert any(p.get('request', {}).get('subtype') == 'rename_session' and p['request']['title'] == title for p in sent)
        claude_session = window.thread_id
        assert claude_session and window.sessions == {'codex': codex_thread, 'claude': claude_session}
        assert window.messages[-1]['text'] == 'Claude continued' and window.messages[-1]['agent'] == 'claude'
        assert window.history.get(conversation)['name'] == title
        # A terminal agent's request carries the conversation too.
        window.agent_select.set_selected(window.agent_ids.index('gemini'))
        assert window.content.get_visible_child_name() == 'chat' and window.thread_id is None
        with patch.object(window, 'launch_external', return_value=True) as launch:
            assert window.submit('Ask the terminal agent')
        assert 'Claude continued' in launch.call_args.args[0] and 'Blue is configured.' in launch.call_args.args[0]
        window.finish_activity('external_unverified')
        # Back in Codex, its own session resumes and reads only what it missed.
        window.agent_select.set_selected(window.agent_ids.index('codex'))
        assert window.thread_id == codex_thread
        assert [m['role'] for m in window.messages].count(SWITCH_ROLE) == 2, 'Gemini said nothing here'
        backend.start_thread.return_value = {'thread': {'id': codex_thread}}
        with patch('app.shutil.which', return_value='/usr/bin/codex'):
            assert window.submit('Back in Codex')
        wait(lambda: not window.delivery_pending)
        assert backend.start_thread.call_args.args[2] == codex_thread
        prompt = backend.turn.call_args.args[1]
        assert 'since your last turn' in prompt and 'Claude continued' in prompt and 'CONTINUE-IN-CLAUDE' in prompt
        assert 'Blue is configured.' not in prompt, 'The resumed session already has its own turns'
        assert workflow_text() not in prompt
        window.event({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}})
        record = window.history.get(conversation)
        assert record['agents'] == ['codex', 'claude'] and record['agent'] == 'codex'
        assert record['sessions'] == {'codex': codex_thread, 'claude': claude_session}
        window.show_history()
        assert any(isinstance(w, Gtk.Label) and w.get_text().startswith('Codex, Claude Code · ')
                   for w in widgets(window.history_panel))
        window.history_panel.destroy()
        window.setup()
        assert window.pages.get_visible_child_name() == "settings" and window.settings_tab.get_active()
        # Updates: installing on its own is opt-in, the switch is saved, and a
        # check with automatic updates off only reports.
        auto = next(w for w in widgets(window.setup_panel) if isinstance(w, Gtk.Switch))
        assert not auto.get_active(), "Update automatically starts off"
        auto.set_active(True)
        assert window.settings["auto_update"] is True
        auto.set_active(False)
        assert window.settings["auto_update"] is False
        window.updater.fetch = lambda: {"tag": "v9.9.9", "version": "9.9.9", "url": "", "notes": ""}
        window.updater.path = Path(env["XDG_STATE_HOME"]) / "update.json"
        window.check_updates(force=True)
        wait(lambda: not window.update_checking)
        assert "9.9.9" in window.update_label.get_text() and window.update_now.get_visible()
        assert "installed" not in window.updater.state
        assert window.setup_panel.get_parent() is not None and not window.overlays(), "Settings is a tab, not an overlay"
        project_link = next(w for w in widgets(window.setup_panel) if isinstance(w, Gtk.LinkButton))
        assert project_link.get_uri() == 'https://github.com/JohanKRS/omarchy-settings-sync'
        version = json.loads((Path(__file__).resolve().parents[1] / 'manifest.json').read_text())['version']
        assert any(isinstance(w, Gtk.Label) and w.get_text() == 'V' + version for w in widgets(window.setup_panel))
        # Links open with the desktop handler after hiding the full-screen overlay.
        with patch("app.Gio.AppInfo.launch_default_for_uri") as launch, patch.object(window, "dismiss") as hide:
            project_link.emit("activate-link")
            launch.assert_called_once_with('https://github.com/JohanKRS/omarchy-settings-sync', None)
            hide.assert_called_once()
        assert all(isinstance(w, Gtk.Label) or not w.has_css_class("settings-item") or w.get_parent().has_css_class("settings-group")
                   for w in widgets(window.setup_panel)), "Settings items sit in sections" 
        window.popup_key(None, Gdk.KEY_Escape, 0, 0)
        assert window.setup_panel not in window.panels and window.pages.get_visible_child_name() == "chat"
        assert window.chat_tab.get_active() and window.get_visible()
        # Customizations tab: a local catalog renders, toggles stage, Apply
        # records the machine choice and hands unfinished parts to the agent.
        import subprocess
        import features_view
        from applier import Outcome
        checkout_dir = Path(env["XDG_DATA_HOME"]) / "omarchy-agent-settings/workspace/repository"
        checkout_dir.mkdir(parents=True, exist_ok=True)
        (checkout_dir / "features.toml").write_text(
            '[[feature]]\nid = "lock"\ntitle = "Super+L locks"\ngroup = "desktop"\n'
            '[[feature.part]]\nkind = "agent"\ntitle = "Check"\ninstructions = "Do it"\n'
            '[[feature]]\nid = "idle"\ntitle = "Idle"\ndefault = "ask"\n'
            '[[feature.part]]\nkind = "agent"\ntitle = "Idle"\ninstructions = "Do it"\n')
        subprocess.run(["git", "init", "-q", str(checkout_dir)], check=True)
        subprocess.run(["git", "-C", str(checkout_dir), "remote", "add", "origin", window.settings["repository"]], check=True)
        page = window.features_page
        page.fetched = time.monotonic()  # The fixture's remote is fictional; never fetch it.
        assert window.sync_button is page.sync_button, "Sync lives in the Customizations tab"
        window.show_page("features")
        wait(lambda: page.snapshot is not None and page.snapshot.features)
        # No machine file yet: a new installation applies nothing until chosen.
        assert page.snapshot.labels == {"lock": "new", "idle": "new"}, page.snapshot.labels
        # Sync refreshes the catalog even with a recent cache, and even while the
        # agent works. No apply or agent handoff; the tab says what it brought.
        def fetch_catalog(workspace, repository, branch, **options):
            with (checkout_dir / "features.toml").open("a") as catalog:
                catalog.write('\n[[feature]]\nid = "extra"\ntitle = "Extra"\ndefault = "on"\n'
                              '[[feature.part]]\nkind = "agent"\ntitle = "Extra"\ninstructions = "Check"\n')
            return checkout_dir, "new-revision", None
        window.busy = True
        window.update_buttons()
        assert page.sync_button.get_sensitive(), "Sync works while the agent does"
        with patch.object(features_view.checkout, "update", side_effect=fetch_catalog) as fetch, \
                patch.object(features_view.checkout, "catch_up") as catch_up, \
                patch.object(features_view, "run_changes") as apply, patch.object(window, "submit") as agent:
            page.sync_button.emit("clicked")
            wait(lambda: not page.loading and "extra" in page.snapshot.labels)
            fetch.assert_called_once()
            assert fetch.call_args.kwargs["fast_forward"] is False
            catch_up.assert_not_called()  # The agent's working copy is left alone.
            apply.assert_not_called()
            agent.assert_not_called()
            assert page.snapshot.labels["extra"] == "new" and not page.staged
            assert page.bar_text.get_text() == page.note and page.note, page.bar_text.get_text()
        window.busy = False
        window.update_buttons()
        from features import Feature
        before = page.snapshot
        later = features_view.Snapshot(checkout=before.checkout, source=before.source, sha="b" * 40,
                                       features=[f for f in before.features if f.id != "lock"]
                                       + [Feature(id="more", title="More", parts=[])])
        before.sha = "a" * 40
        note = features_view.sync_note(before, later)
        assert tr('“{title}” is new', title="More") in note and tr('“{title}” was removed', title="Super+L locks") in note, note
        later.features, later.sha, later.changed = before.features, before.sha, int(time.time())
        when = time.strftime('%H:%M', time.localtime(later.changed))
        assert tr('today at {time}', time=when) in features_view.sync_note(before, later)
        switches = [w for w in widgets(page.listing) if isinstance(w, Gtk.Switch)]
        assert [s.get_active() for s in switches] == [False, False, False]
        switches[1].set_active(True)
        wait(lambda: page.apply_button.get_visible())
        assert not page.sync_button.get_visible()
        page.discard()
        assert not page.staged and page.sync_button.get_visible() and not page.apply_button.get_visible()
        idle = next(f for f in page.snapshot.features if f.id == "idle")
        page.toggled(idle, True)
        wait(lambda: page.apply_button.get_visible())
        def fake_run(win, snapshot, changes):
            return [Outcome(feature, action, mode, delegated=[{"part": feature.parts[0], "action": action, "reason": "needs the agent"}])
                    for feature, action, mode in changes]
        window.publish.set_active(False)  # Never push from the fixture.
        with patch.object(features_view, "run_changes", side_effect=fake_run), patch.object(window, "submit", return_value=True) as handoff, \
                patch.object(features_view.checkout, "publish") as push:
            page.apply_button.emit("clicked")
            wait(lambda: handoff.called)
            assert handoff.call_args.kwargs["features_task"].startswith("APLICAR")
            assert "idle" in handoff.call_args.kwargs["features_task"]
            push.assert_not_called()
        assert 'idle = "on"' in (checkout_dir / f"machines/{page.snapshot.machine_name}.toml").read_text().replace('"idle"', "idle")
        assert window.pages.get_visible_child_name() == "chat"
        wait(lambda: not page.loading)
        # Machines: create and link, rename the linked one, remove another.
        window.show_page("features")
        wait(lambda: not page.loading and page.snapshot.machines)
        page.show_machines()
        content = page.machines_content
        assert page.showing_machines and not window.panels, "Machines is a screen of the tab, not an overlay card"
        window.popup_key(None, Gdk.KEY_Escape, 0, 0)
        assert not page.showing_machines and window.get_visible()
        page.show_machines()
        page.machine_action(content, "create", "laptop")
        wait(lambda: window.settings.get("machine") == "laptop" and not page.loading)
        assert (checkout_dir / "machines/laptop.toml").exists()
        page.show_machines()
        page.machine_action(content, "rename", "laptop", "work-laptop")
        wait(lambda: window.settings.get("machine") == "work-laptop" and not page.loading)
        assert not (checkout_dir / "machines/laptop.toml").exists()
        other = next(info["name"] for info in page.snapshot.machines if info["name"] != "work-laptop")
        (checkout_dir / f"machines/{other}.toml").write_text(
            f'name = "{other}"\ninstall = "old-install"\n\n[features]\nidle = "on"\n')
        page.show_machines()
        page.machine_action(content, "fresh", other)
        wait(lambda: window.settings.get("machine") == other and not page.loading)
        fresh = (checkout_dir / f"machines/{other}.toml").read_text()
        assert "idle" not in fresh and "old-install" not in fresh and 'defaults = "ask"' in fresh, fresh
        wait(lambda: page.snapshot.machine_name == other and not page.loading)
        assert set(page.snapshot.labels.values()) == {"new"}, page.snapshot.labels
        assert page.undecided.get_visible()
        page.decide_new("on")
        assert {e["state"] for e in page.staged.values()} == {"on"} and page.apply_button.get_visible()
        page.discard()
        page.show_machines()
        page.machine_action(content, "use", "work-laptop")
        wait(lambda: window.settings.get("machine") == "work-laptop" and not page.loading)
        page.show_machines()
        page.machine_action(content, "remove", other)
        wait(lambda: not page.loading and not (checkout_dir / f"machines/{other}.toml").exists())
        page.hide_machines()
        # A long list keeps its place when a switch or a removal re-renders it,
        # and focus stays on the control that was used.
        from features import Feature, Part
        page.fetched = time.monotonic()  # Still never fetch the fictional remote.
        page.refresh()
        wait(lambda: not page.loading and page.snapshot.features)
        page.snapshot.features += [Feature(id=f"extra-{n}", title=f"Extra {n}", group="desktop", parts=[
            Part("agent", {"kind": "agent", "title": "Step", "instructions": "Do it"}, 0)]) for n in range(40)]
        page.expanded.add("extra-35")
        page.render()
        adjustment = page.scroll.get_vadjustment()
        wait(lambda: adjustment.get_upper() > adjustment.get_page_size() * 2)
        settle()  # render() holds the old position for two frames; scroll after that.
        adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
        settle()
        bottom = adjustment.get_value()
        assert bottom > 0
        def on_screen(widget):
            # Focusing a control outside the viewport scrolls to it, which is not what is tested here.
            ok, bounds = widget.compute_bounds(page.scroll)
            return ok and bounds.get_y() >= 0 and bounds.get_y() + bounds.get_height() <= page.scroll.get_height()
        remove = page.targets[("extra-35", "removal")]
        assert on_screen(remove), "The panel is too short for this test"
        assert remove.get_label() == tr("Remove from repository")
        remove.grab_focus()
        remove.emit("clicked")
        settle()
        assert page.staged["extra-35"] == {"remove": True}, page.staged
        assert abs(adjustment.get_value() - bottom) < 2, (adjustment.get_value(), bottom)
        assert window.get_focus() is page.targets[("extra-35", "removal")], "Focus stays on the removal control"
        assert page.targets[("extra-35", "removal")].get_label() == tr("Keep in the repository")
        assert not page.targets[("extra-35", "switch")].get_sensitive()
        assert page.bar_text.get_text().startswith(tr('{count} to remove from the repository', count=1))
        used = next(f"extra-{n}" for n in range(39, -1, -1)
                    if n != 35 and on_screen(page.targets[(f"extra-{n}", "switch")]))
        switch = page.targets[(used, "switch")]
        switch.grab_focus()
        switch.set_active(True)
        settle()
        assert abs(adjustment.get_value() - bottom) < 2, (adjustment.get_value(), bottom)
        assert window.get_focus() is page.targets[(used, "switch")]
        page.targets[("extra-35", "removal")].emit("clicked")
        assert "extra-35" not in page.staged
        page.discard()
        page.search.set_text("Extra 1")
        wait(lambda: adjustment.get_value() == 0)  # A new search starts at the top.
        page.search.set_text("")
        # Removing is staged like a switch; Apply deletes it from the repository
        # without a question or the agent when nothing else mentions it.
        page.refresh()
        wait(lambda: not page.loading and len(page.snapshot.features) == 3)
        lock = next(f for f in page.snapshot.features if f.id == "lock")
        page.stage_removal(lock)
        wait(lambda: page.apply_button.get_visible())
        with patch.object(features_view.checkout, "publish", return_value=None) as push, \
                patch.object(window, "submit", return_value=True) as cleanup:
            page.apply_button.emit("clicked")
            wait(lambda: push.called and not page.loading)
            cleanup.assert_not_called()
            published = [Path(path).name for path in push.call_args.args[2]]
            assert "features.toml" in published and push.call_args.args[3] == "Remove customization lock", push.call_args
        assert 'id = "lock"' not in (checkout_dir / "features.toml").read_text()
        assert window.status.get_text() == tr('“{title}” was removed from the repository.', title=lock.title)
        assert window.pages.get_visible_child_name() == "features", "Removing keeps the Customizations tab open"
        wait(lambda: not page.loading and {f.id for f in page.snapshot.features} == {"idle", "extra"})
        wait(lambda: not window.busy)
        # A program opens like any other row, so it can leave the repository too.
        with (checkout_dir / "features.toml").open("a") as catalog:
            catalog.write('\n[[program]]\npackage = "papers"\ntitle = "Papers"\n')
        page.refresh()
        wait(lambda: not page.loading and "program-papers" in page.snapshot.labels)
        papers = next(f for f in page.snapshot.features if f.id == "program-papers")
        assert ("program-papers", "removal") not in page.targets, "A program's details start closed"
        page.toggle_details(papers)
        assert [page.targets[("program-papers", "mode")].get_model().get_string(n) for n in range(3)] == [
            tr("Return to the Omarchy default"), tr("Keep it installed"), tr("Return to how it was before")]
        assert page.targets[("program-papers", "removal")].get_label() == tr("Remove from repository")
        page.targets[("program-papers", "removal")].emit("clicked")
        assert page.staged == {"program-papers": {"remove": True}}, page.staged
        assert not page.targets[("program-papers", "switch")].get_sensitive()
        assert page.targets[("program-papers", "removal")].get_label() == tr("Keep in the repository")
        with patch.object(features_view.checkout, "publish", return_value=None) as push, \
                patch.object(window, "submit", return_value=True) as cleanup:
            page.apply_button.emit("clicked")
            wait(lambda: push.called and not page.loading)
            cleanup.assert_not_called()
            assert push.call_args.args[3] == "Remove customization program-papers", push.call_args
        assert "papers" not in (checkout_dir / "features.toml").read_text()
        wait(lambda: not page.loading and {f.id for f in page.snapshot.features} == {"idle", "extra"})
        wait(lambda: not window.busy)
        # A customization deleted elsewhere that is still applied here gets a
        # notice; undoing it waits for Apply.
        ledger_path = features_view.state_dir(window) / "applied.json"
        ledger = json.loads(ledger_path.read_text()) if ledger_path.exists() else {"version": 1, "features": {}}
        ledger["features"]["gone"] = {"title": "Gone", "parts": {"step": {
            "status": "applied", "kind": "agent", "index": 0,
            "part": {"kind": "agent", "title": "Step", "instructions": "Undo it"}}}}
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        ledger_path.write_text(json.dumps(ledger))
        page.refresh()
        wait(lambda: not page.loading and page.snapshot.orphans)
        assert page.orphan_notice.get_visible()
        assert page.orphan_text.get_text() == tr('“{title}” left the repository but is still applied here.', title="Gone")
        page.orphan_buttons[0].emit("clicked")
        assert page.staged == {"gone": {"orphan": "default"}} and not page.orphan_notice.get_visible()
        assert page.bar_text.get_text().startswith(tr('{count} to undo here', count=1)), page.bar_text.get_text()
        with patch.object(features_view, "run_changes", return_value=[]) as undo, \
                patch.object(features_view.checkout, "publish") as push:
            page.apply_button.emit("clicked")
            wait(lambda: undo.called and not page.loading)
            assert [(f.id, action, mode) for f, action, mode in undo.call_args.args[2]] == [("gone", "off", "default")]
            push.assert_not_called()
        ledger["features"].pop("gone")
        ledger_path.write_text(json.dumps(ledger))
        page.refresh()
        wait(lambda: not page.loading and not page.snapshot.orphans)
        assert not page.orphan_notice.get_visible()
        # New chat opens the empty conversation on its tab, from whichever tab is showing.
        for name in ("features", "settings"):
            window.add_message('You', 'Start over from ' + name, save=False)
            window.setup() if name == "settings" else window.show_page(name)
            wait(lambda: not page.loading)
            assert window.pages.get_visible_child_name() == name and window.new_button.get_sensitive()
            window.new_button.emit("clicked")
            assert window.pages.get_visible_child_name() == "chat" and window.chat_tab.get_active(), name
            assert not window.messages and window.content.get_visible_child_name() == "empty", name
            # The fixture never takes the keyboard, so the window stays inactive: check the focus widget.
            assert window.setup_panel not in window.panels and window.get_focus() is window.input, name
        # Opening a conversation from history does the same.
        window.show_page("features")
        wait(lambda: not page.loading)
        window.show_history()
        record = window.history.entries()[0]
        row = next(w for w in widgets(window.history_panel) if isinstance(w, Gtk.Button)
                   and (w.get_tooltip_text() or '').startswith(record['name']))
        row.emit("clicked")
        assert window.history_id == record['id'] and window.history_panel not in window.panels
        assert window.pages.get_visible_child_name() == "chat" and window.chat_tab.get_active()
        window.close_client()
        with patch.object(window, "quit_if_idle") as cleanup:
            window.popup_key(None, Gdk.KEY_Escape, 0, 0)
            assert not window.get_visible()
            cleanup.assert_called_once()
            window.present()
            wait(lambda: window.get_visible())
            class Gesture:
                def set_state(self, state): self.state = state
            window.popup_click(Gesture(), 1, 0, 0)
            assert not window.get_visible()
        with patch.object(application, "quit") as quit_app:
            window.busy = True
            window.quit_if_idle()
            quit_app.assert_not_called()
            window.busy = False
            window.quit_if_idle()
            quit_app.assert_not_called()
            assert window.idle_timer is not None
            window.present()
            wait(lambda: window.idle_timer is None)
            window.dismiss()
            assert not json.loads(window.attention_file.read_text())["opened"]
            GLib.source_remove(window.idle_timer)
            window.expire_idle()
            quit_app.assert_called_once()
        GLib.source_remove(window.theme_timer)
        GLib.source_remove(window.attention_timer)
        window.destroy()
print("UI smoke passed: layout, questions, resume, cancellation, agent switching, native queues and steering, acknowledgement races, all external queues, terminal, settings, customizations, dismissal")
