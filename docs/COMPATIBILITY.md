# Omarchy compatibility

The plugin is a bar entry point for an agent-assisted configuration sync panel.
It is implemented as a QML widget plus a GTK companion application, rather than
as a copy of the native clock panel tutorial.

## Contracts

| Reference requirement | Implementation |
| --- | --- |
| One repository with a root manifest | `manifest.json`, schema 1, one `bar-widget` kind |
| Permanent non-reserved ID | `community.agent-settings`; no `omarchy.*` namespace or clone-only metadata |
| Author, version, description and license | Declared in the manifest; MIT license at the root |
| Safe relative entry point; no packaged symlinks | `plugin/BarWidget.qml`; checked before release |
| Existing shell process | `Ui.BarWidget` and `Ui.BarIconButton` are hosted by Omarchy; no second Quickshell |
| Open/close lifecycle | `opened`, `open()`, `close()`, `toggle()` and `closeForPopoutSwitch()` forward to the GTK application |
| Shell IPC | `omarchy-shell shell summon`, `hide` and `toggle` route through the live bar widget |
| Popout coordination | The widget requests/releases the bar's active popout when GTK visibility changes |
| User-owned installation | Omarchy installs under `~/.config/omarchy/plugins/`; packaged system files are not modified |
| Normal package installation | The optional first-run bootstrap uses `omarchy pkg add` in a visible terminal |
| Data ownership | Personal configuration belongs in a separate repository and XDG state paths |

The current ID was absent from both active and retired IDs in the marketplace
registry checked during preparation. The marketplace makes the final uniqueness
decision; changing a published ID would require migration planning.

## GTK design and limits

The companion uses GTK4 Layer Shell for monitor-aware placement, focus, Escape
and outside-click behavior. Visibility and pending-question state are shared
through a small local heartbeat file, without conversation text. Expired state
is ignored after 30 seconds. The same file records a task that finished or
failed while the panel was hidden; that mark is not a heartbeat, so it stays
after the idle process exits, until the panel is shown. Shell open/close calls
use the normal application entry point; a hide request never creates an absent
panel.

Quickshell compiles the bar widget's entry file once per shell session and
reuses that copy when Omarchy rebuilds the widget after the plugin's files
change, so a changed `plugin/BarWidget.qml` would show only after the shell
restarts. That file therefore stays the same between releases and loads the
widget from `plugin/BarWidgetContent.qml` at a URL keyed by that file's content:
an update reaches the bar at once, and the shell compiles nothing again while
the content is unchanged.

The bar icon uses Omarchy's shared icon component and dimensions. The GTK panel
reads the active theme's palette, font and control styling. It does not implement
all QML-specific gradient/border tokens, the complete `Style.spacing` contract,
or native Tab navigation between bar popouts. Tab navigates the GTK form. These
are documented architectural differences, not a claim of pixel-identical native
QML rendering.

The interface remains available for up to 60 seconds after an idle close to
speed up reopening, except after an update was installed: then an idle close
ends the process at once so that the next open runs the new code. An update
started from Settings, or one that makes Omarchy reload the bar widget and
close the panel, relaunches the panel in the new version when nothing is
running. Idle agent connections are closed separately. Theme polling
pauses while hidden; the VTE terminal is initialized only when an external CLI
is launched. There is no permanent background sync service.

Dictation tools that type into Hyprland's active window cannot reach a layer
surface: the window behind the panel stays active. Superwhisper therefore
declines to type into the panel and, because a panel holds the keyboard, leaves
the dictation on the clipboard and records why in its runtime `last.json`.
While the panel is shown, `plugin/dictation.py` watches that file and types
such a dictation at the panel's cursor, in the focused field or the composer,
while the panel has the keyboard.
Nothing is read while the panel is hidden, and dictations Superwhisper typed or
pasted elsewhere, or copied by the user's choice, are left alone.

## Validation

Portable checks cover repository packaging, links, JSON, Python/shell syntax,
protocol handling, agent argument construction, context state and model formats.
The graphical smoke test covers layout stability, approvals, questions, session
resume, cancellation, disconnection, terminals and temporary UI retention.

Run these additional checks on a real Omarchy session:

```sh
omarchy plugin validate .
bash tools/lint_qml.sh
python3 tests/ui_smoke.py
omarchy-shell shell summon community.agent-settings '{}'
omarchy-shell shell hide community.agent-settings
omarchy-shell shell toggle community.agent-settings '{}'
```

`lint_qml.sh` supplies a temporary `qs` import alias because Quickshell resolves
that namespace virtually at runtime. It creates no symlink in the plugin.
Confirm disable/re-enable, theme behavior and shell restart before release.
Removal is handled by Omarchy's plugin manager; finish active tasks first and
check that user state remains intact. Multi-monitor and non-default theme scaling
need testing on the target setup.

The local release checks used Omarchy 4.0.5-1, Codex CLI 0.163.0 and Claude Code
2.1.302. OpenCode and Cursor catalog adapters have fixture tests; other agent
accounts have not been exercised in this environment.

## Follow-up support

Codex models whose catalog lists `request_user_input_async`, such as
GPT-6.3-Astra, can ask the user without waiting for the answer. Codex reports
such a question as an `agentMessage` item that carries `questions` (a `title`
and optional string `options`) next to its plain `text`, and expects the answer
as the user's next message. Earlier panels showed only that text. The panel now
opens these questions in the same form as `request_user_input`, with the first
option selected because the tool tells the model it is preselected. The reply
uses Codex's plain answer format, each question quoted and followed by its
answer. It steers the running turn, or starts a new turn when the asking turn
has ended. The form outlives the turn that asked, and the queue waits for it.
Protocol shapes were read from the Codex source on 2026-12-18. The graphical
smoke test covers the form, a turn that ends before the answer, steering,
closing without an answer and repeated items. No live model call was made.

On Omarchy 4.6.1-1 with Codex CLI 0.177.1, the shared model cache sometimes
lacked the configured GPT-6.3-Astra model. Both `codex debug models` and
the app server's `model/list` returned seven effort levels, including
`persistent`. The 0.2.10 panel recovered the missing model in the background
and kept the selected effort through a manual refresh. These checks used
isolated panel settings and the installed CLI without sending a prompt.
The protocol fixture checks the effort sent to `turn/start`.

The 0.1.13 update was checked on Omarchy 4.0.6-1, GTK 4.24, Codex CLI
0.164.0 and Claude Code 2.1.310. Codex's installed app-server schema confirms
`localImage` input for turn start and steering; Claude's documented streaming
input uses base64 PNG content blocks. Protocol fixtures cover delivery, invalid
attachments and queue persistence without live model calls. Graphical checks
cover clipboard callbacks, removable thumbnails, image-only prompts, queue edits,
Codex steering, Claude interrupt-and-continue, long-prompt caret visibility,
compact wrapped tables and horizontal overflow. The clipboard fixture uses
synthetic textures without replacing the user's real clipboard. History fixtures
verify native session resume, repository/branch restoration, per-conversation
drafts and queues, search, active-task guards and continuing a legacy transcript
without inventing a session ID. The portable suite now contains 61 tests.


The 0.1.12 update shows the installed manifest version in a small Settings
footer. Visual inspection confirms its bottom-right placement. The 51 portable
tests, Portuguese graphical smoke test and launcher test pass.

The 0.1.11 update names new native conversations through Codex's
`thread/name/set` and Claude Code's `rename_session` control request. Isolated
startup probes confirmed that Codex 0.163.0 and Claude Code 2.1.306 accept these
requests without a model turn. The 51 portable tests and Portuguese graphical
smoke test cover literal Unicode titles, action names, safe unique archive
filenames, naming only once, resume preservation and continuing after a naming
failure. Existing native conversations are not renamed retroactively.

The 0.1.10 update makes the existing-customization review visible directly in
Settings and clarifies that system, bundled-app and third-party app settings
can be synchronized. All 46 portable tests, the Portuguese graphical test and
the launcher smoke test pass. The graphical fixture verifies that the review
button is visible immediately, validates its repository and stays disabled
during active work. Updated previews use synthetic data.

The 0.1.9 update directs Codex and Claude Code to their native structured question
tools in the shared workflow and in every request, including the short sync
path. Codex thread start/resume sets `features.default_mode_request_user_input`
for that thread; it does not write global configuration. This feature is under
development in the tested Codex CLI 0.163.0. The installed server accepted the
override on an ephemeral thread, and its prompt renderer confirmed availability
in Default mode, without making an inference request.

The 46 portable tests and Portuguese graphical test cover thread configuration,
native replies, diagnostic questions without selection keywords, and Codex
`serverRequest/resolved` cleanup, including repeated and unrelated-thread events.
Claude's structured question, free-text and multiple-choice fixtures also pass.
These checks validate the integration; the model still chooses when to call the
tool. Prose-only alternatives keep the existing conservative fallback parser.
The optional existing-customization review is an explicit Settings action. Its
fixtures cover repository validation, no automatic scan on opening, publication
preferences, and disabling the action during active work.

The 0.1.8 update adds clickable alternatives to explicit choice questions in
native Codex/Claude conversation messages. Parser tests cover numbered, bulleted
and lettered alternatives, supported languages, formatting and ordinary lists
that must stay text. Graphical fixtures cover active Codex direction, idle
continuation, Claude interrupt-and-continue, draft/queue preservation, repeated
clicks and unknown delivery. Structured question dialogs are unchanged.

External agents now start interactively without prompt-bearing arguments; the
user copies the initial request and pastes/sends it through the CLI input. The
same behavior applies when VTE is unavailable. Fixtures cover every adapter,
both launch paths, exact copied content and failed terminal launches. These
checks verify the plugin's transport and UI, not live third-party accounts.

The 0.1.7 update keeps the queue inline above the composer, limits its height and
renders message formatting with native GTK widgets. Its 38 portable tests cover
tables, nested formatting, escaping, links and partial streaming input as well as
the existing protocols. The Portuguese graphical test covers the queue's layout
and actions, Markdown tables, jump-to-latest and activity-indicator recreation.
Synthetic screenshot capture also compares activity frames after reopening to
verify animation. The GTK 4.24 spinner workaround replaces only the unmapped
indicator; it does not override the desktop's motion preference.

The 0.1.6 update adds separate native Claude permission settings using
`--permission-mode auto|default|acceptEdits|plan`. Protocol tests check launch
arguments and invalid modes; the graphical test covers independent persistence,
changing modes between turns while retaining the session, and terminal resume.
The UI also checks that Stop is visible only during work and that the terminal
and Send/Queue controls share their right edge. The 31 portable tests and the
extended graphical test passed with the installed CLI versions listed above.
These protocol checks use fixtures, rather than live model calls. Mode semantics
follow the [Claude permission documentation](https://code.claude.com/docs/en/permission-modes).

| Agent integration | Queue | Direction during work |
| --- | --- | --- |
| Codex app-server | Local durable queue, automatically dispatched after `turn/completed` | `turn/steer` with `expectedTurnId` |
| Claude stream-json | Local durable queue, automatically dispatched after a result | Interrupt acknowledgement plus terminal result, then a new input in the same session |
| All embedded CLIs | Local durable queue, manually copied into the native input | Use the running CLI's own controls; native capabilities vary |

Only a successful native completion advances the automatic queue. Stop, errors,
disconnection and restart require explicit resume. Unconfirmed transport
delivery is retained and requires review instead of automatic retry. Queue
entries retain their publication choice and cannot dispatch into a different
repository, branch or native conversation.

The installed Codex 0.163.0 schema includes `turn/steer`. Protocol fixtures and
the graphical smoke test cover native follow-up sequencing, interrupted Claude
continuation, uncertain delivery and all external agent queue/copy controls.
These checks do not establish live model behavior or queue/steering support in
every third-party CLI. Terminal automation deliberately does not guess when
those agents have finished a response or are waiting for a permission answer.

The 0.1.4 build passed 29 portable tests, the extended graphical test in
Portuguese, the D-Bus launcher test, manifest validation, QML lint and syntax
checks. The synthetic panel previews were regenerated and inspected.

Protocol references: [Codex App Server](https://learn.chatgpt.com/docs/app-server#steer-an-active-turn)
and [Claude streaming input](https://code.claude.com/docs/en/agent-sdk/streaming-vs-single-mode).

The prepared 0.1.3 build passed the Omarchy manifest validator, QML lint, 22
portable tests, the graphical smoke test and the D-Bus launcher smoke test.
Live shell checks passed for summon, hide, toggle, switching to the clock popout
and disabling/re-enabling the widget. Reopening reused the same process and the
bar layout remained unchanged. Synthetic screenshots were inspected before
packaging. These local checks do not replace marketplace review.

## References

- [Marketplace development guide](https://plugins.omarchy.org/develop.html)
- [Marketplace publishing guide](https://plugins.omarchy.org/publish.html)
- [Official Omarchy shell reference](https://github.com/omacom/omarchy/blob/quattro/docs/omarchy-shell.md)
- [Marketplace submission requirements](https://github.com/omacom/omarchy-plugin-marketplace/blob/main/SUBMISSION.md)
- [Marketplace security baseline](https://github.com/omacom/omarchy-plugin-marketplace/blob/main/SECURITY.md)

## Customizations catalog

The 0.2.7 GTK fixture clicks Sync against a simulated remote catalog, checks
that a new default-on entry appears switched off, and verifies that an explicit
Apply sends selected work to the agent. It now clicks Sync while the agent is
busy, checks that the working copy is not fast-forwarded and that the bar
reports what Sync brought, and stages and applies undoing a customization that
left the repository while still applied on this machine.

The 0.2.0 update was checked on Omarchy 4.0.6-1, GTK 4.24.1, Codex CLI 0.166.0
and Claude Code 2.1.317. The portable suite contains 91 tests: catalog parsing
and validation, every part kind's apply and revert (including byte-identical
round trips of Omarchy's shell.json), one-prompt administrator batches, ledger
orphans, machine registry operations, publishing only the machine file, the
post-update review against shipped defaults, and release-tag self-updates
against local Git fixtures. A real 35-item catalog was simulated on a clean home
seeded from `/usr/share/omarchy/config`: 46 plugin parts applied without errors,
20 were left for the agent, and turning everything off restored every file. The
post-update review was exercised against the cached Omarchy 4.0.5-1 package.
The graphical smoke test covers the Customizations, machines and Settings tabs.

