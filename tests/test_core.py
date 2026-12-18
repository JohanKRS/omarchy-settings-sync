import json
import os
from pathlib import Path
import queue
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin"))
from core import (AGENTS, CodexClient, RpcError, external_command, make_prompt, permission_options, private_write,
                  publication_note, repository_url, workflow_digest, workflow_text)
from i18n import language
from context import snapshot, repository_state, begin_task, finish_task


class ConfigurationTest(unittest.TestCase):
    def test_urls_and_no_embedded_credentials_or_commands(self):
        self.assertEqual(repository_url("team/dotfiles"), "https://github.com/team/dotfiles")
        self.assertEqual(repository_url("git@example.com:team/dotfiles.git"), "git@example.com:team/dotfiles.git")
        for value in ["--upload-pack=x", "ext::sh code", "https://token@github.com/a/b",
                      "https://github.com/a/../b", "git@host:../repo", "git@host:repo",
                      "https://github.com/a/b?token=secret", "a/b\n--upload-pack=x"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                repository_url(value)

    def test_sync_prompt_is_independent_and_local_only_is_explicit(self):
        prompt = make_prompt("Sync", repository="sample/dotfiles", sync=True, publish=False)
        self.assertIn("https://github.com/sample/dotfiles", prompt)
        self.assertIn("DESLIGADO", prompt)
        self.assertIn("HEAD", prompt)
        self.assertIn("last-sync.json", prompt)
        self.assertIn('request_user_input (Codex)', prompt)
        self.assertIn('AskUserQuestion (Claude Code)', prompt)
        self.assertNotIn("JohanKRS", prompt)
        create = make_prompt("", repository="sample/new", create=True)
        self.assertIn("PRIVADO", create)

    def test_a_session_receives_the_procedure_once(self):
        first = make_prompt('Change my wallpaper', repository='sample/dotfiles')
        later = make_prompt('Now the lock screen', repository='sample/dotfiles', thread_id='thread', workflow_sent=True)
        self.assertIn(workflow_text(), first)
        self.assertNotIn(workflow_text(), later)
        self.assertIn('plugin/WORKFLOW.md', later)
        self.assertIn('leia esse arquivo', later)
        self.assertIn('Now the lock screen', later)
        self.assertIn('Salvar no repositório está LIGADO', later)
        self.assertLess(len(later), len(first) - 10000)
        self.assertEqual(workflow_digest(workflow_text()), workflow_digest(workflow_text()))
        self.assertNotEqual(workflow_digest(workflow_text()), workflow_digest(workflow_text() + 'x'))

    def test_a_session_receives_the_context_and_saved_list_once(self):
        with tempfile.TemporaryDirectory() as temp:
            checkout = Path(temp) / 'checkout'
            checkout.mkdir()
            (checkout / 'features.toml').write_text(
                '[[feature]]\nid = "idle"\ntitle = "Screensaver after 5 minutes"\n[[feature.part]]\nkind = "json"\n'
                'dest = "~/.config/omarchy/shell.json"\nvalues = { "idle.lock" = 600 }\n')
            locations = {"state": Path(temp) / "state", "workspace": Path(temp) / "workspace"}
            options = dict(repository='sample/dotfiles', branch='main', locations=locations, checkout=checkout,
                           machine='desk', thread_id='thread', workflow_sent=True)
            first = make_prompt('Lock after 15 minutes', **options)
            self.assertIn('- idle: Screensaver after 5 minutes', first)
            self.assertIn('Contexto local observado', first)
            self.assertEqual(set(first.sent), {'context', 'catalog'})
            later = make_prompt('Now the wallpaper', context_sent=first.sent, **options)
            self.assertEqual(later.sent, first.sent)
            self.assertNotIn('- idle: Screensaver', later)
            self.assertNotIn('Contexto local observado', later)
            self.assertNotIn('machines/desk.toml', later)
            self.assertIn('as mesmas listadas antes nesta sessão', later)
            self.assertIn('leia features.toml', later)
            self.assertIn('last-sync.json', later)
            # The request, the repository and the publication choice are always stated.
            for expected in ('Now the wallpaper', 'https://github.com/sample/dotfiles', 'Branch: main',
                             'Salvar no repositório está LIGADO', str(checkout), 'Idioma da interface',
                             'request_user_input (Codex)', 'AskUserQuestion (Claude Code)'):
                self.assertIn(expected, later)
            self.assertLess(len(later), len(first) - 300)
            local = make_prompt('Only here', context_sent=first.sent, publish=False, **options)
            self.assertIn('DESLIGADO', local)
            # A changed catalog or context is sent again; a task does not change what the session knows of the list.
            (checkout / 'features.toml').write_text((checkout / 'features.toml').read_text().replace('5 minutes', '10 minutes'))
            changed = make_prompt('Lock after 20 minutes', context_sent=first.sent, **options)
            self.assertIn('- idle: Screensaver after 10 minutes', changed)
            self.assertNotEqual(changed.sent['catalog'], first.sent['catalog'])
            self.assertEqual(changed.sent['context'], first.sent['context'])
            task = make_prompt('', features_task='APLICAR CONFIGURAÇÕES DO CATÁLOGO', context_sent=changed.sent, **options)
            self.assertEqual(task.sent['catalog'], changed.sent['catalog'])
            moved = make_prompt('Lock', context_sent=first.sent, **dict(options, machine='laptop'))
            self.assertIn('Contexto local observado', moved)
            # A failure the session may not know about repeats the context.
            failed = begin_task(locations, 'https://github.com/sample/dotfiles', 'main', 'change', 'codex', private_write)
            finish_task(failed, 'failed', private_write)
            after_failure = make_prompt('Try again', context_sent=first.sent, **options)
            self.assertIn('Contexto local observado', after_failure)
            self.assertIn('"failed"', after_failure)
            done = begin_task(locations, 'https://github.com/sample/dotfiles', 'main', 'change', 'codex', private_write)
            finish_task(done, 'response_completed', private_write, {'input': 10, 'cached': 8, 'output': 2})
            # Its recovery changes the scenario once more, and then the session is up to date.
            recovered = make_prompt('Next', context_sent=after_failure.sent, **options)
            self.assertIn('"existing_workspace"', recovered)
            steady = make_prompt('And then', context_sent=recovered.sent, **options)
            self.assertNotIn('Contexto local observado', steady)
            # Token counts stay in the record for the person and never reach the agent.
            self.assertNotIn('usage', snapshot(locations, 'https://github.com/sample/dotfiles', 'main')['last_task'])
            self.assertNotIn('"cached"', make_prompt('Show', **options))

    def test_a_message_added_to_a_running_turn_states_its_own_push_choice(self):
        local = publication_note(False)
        self.assertIn('DESLIGADO', local)
        self.assertIn('esta mensagem', local)
        self.assertIn('LIGADO', publication_note(True))
        self.assertNotIn('DESLIGADO', publication_note(True))

    def test_change_requests_list_saved_customizations_to_extend(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / 'features.toml').write_text(
                '[[feature]]\nid = "idle"\ntitle = "Screensaver after 5 minutes"\n[[feature.part]]\nkind = "json"\n'
                'dest = "~/.config/omarchy/shell.json"\nvalues = { "idle.lock" = 600 }\n')
            change = make_prompt('Lock after 15 minutes', repository='sample/dotfiles', checkout=Path(temp))
            self.assertIn('Personalizações já salvas no catálogo', change)
            self.assertIn('- idle: Screensaver after 5 minutes', change)
            self.assertIn('Extend, never duplicate', change)
            sync = make_prompt('Sync', repository='sample/dotfiles', sync=True, checkout=Path(temp))
            self.assertNotIn('Personalizações já salvas', sync)
            empty = make_prompt('Lock after 15 minutes', repository='sample/dotfiles', checkout=Path(temp) / 'none')
            self.assertNotIn('Personalizações já salvas', empty)

    def test_existing_customization_review_is_explicit_and_respects_publication(self):
        ordinary = make_prompt('Change my wallpaper', repository='sample/dotfiles')
        self.assertNotIn('REVISAR PERSONALIZAÇÕES ATUAIS', ordinary)
        for publish in (True, False):
            with self.subTest(publish=publish):
                prompt = make_prompt('Review', repository='sample/dotfiles',
                                     review_existing=True, publish=publish)
                self.assertIn('REVISAR PERSONALIZAÇÕES ATUAIS', prompt)
                self.assertIn('escolher o que incluir antes de gravar no repositório', prompt)
                self.assertIn('Não altere as configurações ativas', prompt)
                self.assertIn('LIGADO' if publish else 'DESLIGADO', prompt)
                self.assertNotIn('SETUP:', prompt)
                self.assertNotIn('SINCRONIZAR AGORA', prompt)

    def test_all_adapters_launch_interactively_without_a_prompt_channel_in_argv(self):
        expected = {
            'codex': ['codex', '--approve-for-me'],
            'claude': ['claude', '--permission-mode', 'auto'],
            'hermes': ['hermes', 'chat', '--tui'],
            'cursor-agent': ['cursor-agent', 'agent'],
            'openclaw': ['omarchy-launch-openclaw', '--tui'],
        }
        for agent in AGENTS:
            with self.subTest(agent=agent):
                cmd = external_command(agent)
                self.assertEqual(cmd, expected.get(agent, [agent]))
                self.assertFalse(any(x in cmd for x in ("--yolo", "--dangerously-skip-permissions", "--allow-all")))
                # The builder cannot accept a private prompt, even accidentally.
                with self.assertRaises(TypeError):
                    external_command(agent, 'private request')
        cmd = external_command("claude", model="opus", effort="high")
        self.assertEqual(cmd[cmd.index("--model") + 1], "opus")
        self.assertEqual(cmd[cmd.index("--effort") + 1], "high")
        with self.assertRaises(ValueError):
            external_command("unknown")
        self.assertEqual(external_command('opencode', model='model', effort='high'),
                         ['opencode', '--model', 'model', '--variant', 'high'])
        for agent in ('pi', 'omp'):
            self.assertEqual(external_command(agent, model='model', effort='high'),
                             [agent, '--model', 'model', '--thinking', 'high'])

    def test_private_state_and_read_only_permissions(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "state" / "settings.json"
            private_write(target, {"repository": "one/two"})
            private_write(target, {"repository": "three/four"})
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(target.read_text())["repository"], "three/four")
        self.assertEqual(permission_options("read")["approvalPolicy"], "never")
        self.assertEqual(permission_options("ask")["approvalsReviewer"], "user")
        self.assertEqual(permission_options("auto")["approvalsReviewer"], "auto_review")

    def test_app_locale_and_english_fallback(self):
        for env, expected in [
            ({"LANG": "en_US.UTF-8"}, "en"),
            ({"LANG": "pt_BR.UTF-8"}, "pt"),
            ({"LANG": "es_ES.UTF-8"}, "es"),
            ({"LANG": "pt_BR", "LC_ALL": "C.UTF-8"}, "en"),
            ({"LANGUAGE": "es:en", "LANG": "en_US"}, "es"),
            ({"LANG": "ja_JP"}, "en"),
        ]:
            self.assertEqual(language(env), expected)


class ProtocolTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.events = queue.Queue()
        self.client = CodexClient(
            self.events.put, command=[sys.executable, str(Path(__file__).with_name("fake_server.py"))],
            workspace=self.temp.name, log=Path(self.temp.name) / "log",
        )
        self.client.start()

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def test_models_resume_controls_and_approval_roundtrip(self):
        self.assertEqual([m["model"] for m in self.client.models()], ["first", "second"])
        start = self.client.start_thread("selected-model", "ask", "previous-thread")
        self.assertEqual(start["thread"]["id"], "previous-thread")
        self.assertEqual(start["received"]["approvalPolicy"], "on-request")
        self.assertEqual(start["received"]["model"], "selected-model")
        turn = self.client.turn("previous-thread", "literal prompt", "selected-model", "high")
        self.assertEqual(turn["received"]["effort"], "high")
        self.assertEqual(turn["received"]["input"][0]["text"], "literal prompt")
        self.assertEqual(self.events.get(timeout=3)["method"], "item/agentMessage/delta")
        approval = self.events.get(timeout=3)
        self.client.respond(approval["id"], {"decision": "decline"})
        completed = self.events.get(timeout=3)
        self.assertEqual(completed["params"]["approval"], {"decision": "decline"})

    def test_structured_questions_enabled_for_new_and_resumed_threads(self):
        for thread_id in (None, 'previous-thread'):
            with self.subTest(thread_id=thread_id):
                result = self.client.start_thread(mode='ask', thread_id=thread_id)
                self.assertEqual(result['received']['config'], {
                    'features.default_mode_request_user_input': True})
                self.assertEqual(result['received']['sandbox'], 'workspace-write')
                self.assertEqual(result['received']['approvalsReviewer'], 'user')

    def test_persistent_effort_is_sent_verbatim(self):
        turn = self.client.turn("thread-test", "Test", "gpt-6.3-astra", "persistent")
        self.assertEqual(turn["received"]["effort"], "persistent")
        self.assertEqual(turn["received"]["model"], "gpt-6.3-astra")

    def test_conversation_name_uses_native_metadata(self):
        result = self.client.set_thread_name('thread-test', 'Settings Sync · Fonte do terminal')
        self.assertEqual(result['received'], {
            'threadId': 'thread-test', 'name': 'Settings Sync · Fonte do terminal'})
        self.assertTrue(self.events.empty(), 'Naming must not start a model turn')

    def test_structured_question_answer_roundtrip(self):
        self.client.request('test/question', {})
        question = self.events.get(timeout=3)
        self.assertEqual(question['method'], 'item/tool/requestUserInput')
        answer = {'answers': {'appearance': {'answers': ['Browser spinner']}}}
        self.client.respond(question['id'], answer)
        resolved = self.events.get(timeout=3)
        self.assertEqual(resolved['method'], 'serverRequest/resolved')
        self.assertEqual(resolved['params']['requestId'], question['id'])
        self.assertEqual(resolved['params']['received'], answer)

    def test_errors_and_disconnect_release_pending_request(self):
        with self.assertRaisesRegex(RpcError, "expected error"):
            self.client.request("test/error", {})
        with self.assertRaises(RpcError):
            self.client.request("test/disconnect", {}, timeout=3)

    def test_steering_targets_existing_turn_without_model_overrides(self):
        self.client.turn('thread-test', 'first message')
        result = self.client.steer('thread-test', 'turn-test', 'focus on the keyboard')
        self.assertEqual(result['turnId'], 'turn-test')
        self.assertEqual(result['received'], {
            'threadId': 'thread-test', 'expectedTurnId': 'turn-test',
            'input': [{'type': 'text', 'text': 'focus on the keyboard'}],
        })
        with self.assertRaisesRegex(RpcError, 'Turn mismatch'):
            self.client.steer('thread-test', 'stale-turn', 'must not target a successor')


class ContextTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.locations = {"state": Path(self.temp.name) / "state",
                          "workspace": Path(self.temp.name) / "workspace"}
        self.repo = "https://github.com/example/dotfiles"
        self.record_path = repository_state(self.locations, self.repo) / "last-sync.json"
        self.record = {"repository": self.repo, "branch": "main", "sha": "a" * 40,
                       "status": "complete", "pending": [], "date": "2026-01-01"}

    def tearDown(self):
        self.temp.cleanup()

    def test_first_use_does_not_assume_new_machine_or_empty_repository(self):
        state = snapshot(self.locations, self.repo, "main")
        self.assertEqual(state["scenario"], "first_plugin_use_existing_system")
        self.assertEqual(state["remote_state"], "unknown_until_checked")
        self.assertIsNone(state["last_applied_sha"])

    def test_complete_sync_uses_short_remote_only_prompt(self):
        private_write(self.record_path, self.record)
        prompt = make_prompt("Sync", repository=self.repo, branch="main", sync=True, locations=self.locations)
        self.assertIn("VERIFICAÇÃO RÁPIDA", prompt)
        self.assertIn('request_user_input (Codex)', prompt)
        self.assertIn('AskUserQuestion (Claude Code)', prompt)
        self.assertIn("No changes.", prompt)
        self.assertIn("Não examine arquivos locais", prompt)
        self.assertIn("a" * 40, prompt)
        self.assertNotIn("## Prepare", prompt)

    def test_partial_sync_cannot_claim_no_changes(self):
        private_write(self.record_path, dict(self.record, status="partial", pending=["keyboard"]))
        state = snapshot(self.locations, self.repo, "main", operation="sync")
        self.assertEqual(state["scenario"], "resume_and_verify")
        self.assertIsNone(state["last_applied_sha"])
        prompt = make_prompt("Sync", repository=self.repo, branch="main", sync=True, locations=self.locations)
        self.assertNotIn("SINCRONIZAR — VERIFICAÇÃO RÁPIDA", prompt)

    def test_records_are_bound_to_repository_and_branch(self):
        private_write(self.record_path, self.record)
        state = snapshot(self.locations, self.repo, "other", operation="sync")
        self.assertIsNone(state["last_applied_sha"])
        state = snapshot(self.locations, "https://github.com/other/dotfiles", "main", operation="sync")
        self.assertIsNone(state["last_applied_sha"])
        ssh = repository_state(self.locations, "git@github.com:example/dotfiles.git")
        self.assertEqual(ssh, self.record_path.parent)

    def test_history_is_not_proof_of_success_and_retry_keeps_context(self):
        task = begin_task(self.locations, self.repo, "main", "sync", "claude", private_write)
        state = snapshot(self.locations, self.repo, "main", operation="sync")
        self.assertEqual(state["scenario"], "resume_and_verify")
        finish_task(task, "response_completed", private_write)
        state = snapshot(self.locations, self.repo, "main", operation="sync")
        self.assertEqual(state["previous_tasks"], 1)
        self.assertIsNone(state["last_applied_sha"])


if __name__ == "__main__":
    unittest.main()
