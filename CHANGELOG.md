# Changelog

## 0.2.13 — 2026-12-21

- **An answer to the agent's question can push only if the task that asked
  allowed it for every message.** This applies to questions in the Your input
  form, which can be answered after the task ends, and to the option buttons
  in a reply. Before, an answer sent after the task ended used the switch as
  it was then, which may have been turned on for queued messages. Now the
  answer follows the task that asked. If a local-only message was sent into
  that task while it ran, the question may be about that message, so the
  answer stays local-only. Replies restored from an older conversation without
  that choice are treated as local-only. To publish after all, send a new
  message with Push changes on.

## 0.2.12 — 2026-12-18

- **Programs can be removed from the repository.** Rows in the Programs
  list now have the same arrow as other customizations. It opens what turning
  the program off does on this machine (keep it installed or uninstalled, or
  return to how it was before) and **Remove from repository**, which waits
  for Apply like any other removal.
- **Questions from GPT-6.3-Astra open as choices again.** Newer Codex models
  ask through a question tool that does not wait for the answer, and the panel
  showed those questions only as text in the conversation. They now open in
  the same **Your input** form, with the first option selected and a field for
  your own answer. The answer joins the running task, or starts the next
  message once the task has ended. The form stays open after the agent stops,
  and queued messages wait until you answer or close it.
- **See how much of each reply came from the agent's cache.** When Codex or
  Claude finishes a reply, the status line shows the share of its input that
  was read from the prompt cache, and its tooltip gives the token counts,
  including the approvals Codex reviewed automatically. The counts are also
  kept with each task in the local activity record; they are the agents' own
  figures, not a bill.
- **Follow-up messages repeat less.** A conversation receives the plugin's
  paths, this machine, the sync state and the list of saved customizations
  with its first message, and again only when they change, after a task
  failed, or after the agent summarized the conversation. A new Claude
  conversation reads the plugin's procedure from its system prompt, which the
  cache shares across conversations and Claude keeps when it summarizes.

## 0.2.11 — 2026-12-13

- **A system file edited while the password prompt waits is left alone.**
  Each administrator step now carries the state the destination had when the
  panel queued it, and checks it again as root after the password is entered.
  A system file that someone edited, created or removed in the meantime is
  neither overwritten nor removed, and the step is reported as failed.

## 0.2.10 — 2026-12-12

- **Choose the effort for GPT-6.3-Astra before sending your first message.**
  When the local Codex cache lacks your selected model, Settings Sync now
  asks the installed CLI for its models in the background. **Refresh models**
  also queries the CLI. You can keep your saved effort while the list loads.
- The effort menu includes **Persistent** when Codex offers it for the model.
  A failed refresh keeps the existing choices. No conversation or configuration
  sync starts during model discovery.

## 0.2.9 — 2026-12-09

- **Administrator steps can no longer be swapped while the password prompt
  waits.** The steps go to `pkexec` on its command line instead of in a script
  file in the plugin's state folder. A system file is installed only if its
  content still matches what the panel checked when it queued the step. A
  file that changed in between is left as it was and reported as failed.
- **Update automatically is now off by default.** The panel still checks for a
  new release once a day and shows it in **Settings → About** with **Update
  now**. A marketplace review covers one exact commit, so a newer release is
  installed only when you ask for it. If you turned the switch on or off
  yourself before, that choice is kept.

## 0.2.8 — 2026-11-25

- **Switching agents keeps the conversation.** Changing the agent in the
  Conversation tab keeps the messages, the draft and the queued messages. An
  agent new to the conversation receives the transcript so far with its first
  request. An agent that already took part resumes its own session and
  receives only what was said with other agents since its last turn. Terminal
  agents get the transcript in the copied request, and their replies stay in
  the terminal. A "Continuing with <agent>" line marks the switch, and History
  lists every agent in a conversation.
- The plugin's procedure is sent only with a session's first message. Later
  messages point to the file, so a follow-up request drops from about 16.8 KB
  to 1.7 KB. After a plugin update changes the procedure, the new one is sent
  once.
- **Sync** works while the agent is busy. It reads the repository without
  touching the agent's working copy. When the working copy cannot
  fast-forward, the list still shows the repository and says why.
- After Sync, the bar says what changed: new and removed customizations, or
  nothing new since the repository's last change.
- A customization deleted from the repository that is still applied here shows
  a notice with **Undo here** or **Keep here**. Either one runs on Apply.

## 0.2.7 — 2026-11-23

- **Sync** now refreshes the customization catalog for review. New entries appear
  with their switches off, including entries whose catalog default is on.
- Click **Apply** to apply your selected switches. Repositories without a catalog
  offer **Create catalog** as a separate action.

## 0.2.6 — 2026-11-21

- **Push changes** can be set for messages queued while the agent is working.
  The box under the message field stays available during a task and applies
  to the messages you queue then; the running task keeps the choice it
  started with. Each queued message also shows its own box, which you can
  change until it is sent. An answer to the agent's question keeps the running
  task's choice. When Codex receives a message in its running task with
  **Direct now** or Ctrl+Enter and that message's choice differs, the message
  tells it.

## 0.2.5 — 2026-11-15

- A newly installed version starts without waiting. Closing the panel used to
  keep the old version in memory for a minute, so reopening still showed it,
  although the message said to close and reopen. Now closing ends the old
  version at once when nothing is running, and the next open runs the new
  one. **Check now** in Settings reopens the panel in the new version
  straight away, back on Settings, and so does an update that makes Omarchy
  reload the bar icon and close the panel. Work in progress, queued messages
  and the composer draft are kept.
- Updates now reach the bar icon too. Omarchy reused the bar widget it had
  compiled when the session started, so a new version's icon, such as the
  0.2.4 finished check, appeared only after `omarchy restart shell` or a new
  login. The widget's entry file now stays the same and loads the icon from a
  second file, which is read again whenever it changes. This takes effect from
  the next time the shell starts after installing this version.

## 0.2.4 — 2026-11-15

- The bar icon shows when the agent has finished: if everything you asked for,
  queued follow-ups included, ends while the panel is hidden, a check in the
  theme's accent colour appears beside the icon until you open the panel. It
  stays after the idle panel process closes. A task that stops with an error
  instead shows the alert colour and dot used for pending questions, and the
  tooltip says which one it is. Tasks you watched finish, or stopped yourself,
  are not marked.
- The question dot no longer changes the icon's size or position on Omarchy
  versions that fit custom bar icons by their painted bounds.

## 0.2.3 — 2026-11-11

- **New chat** opens the empty Conversation tab with the composer focused,
  even when Customizations or Settings was showing, where nothing seemed to
  happen before. Opening a conversation from history does the same.
- Requests that change something already saved extend that customization
  instead of adding a second switch: the agent receives the saved list and
  keeps the existing `id`, and validation rejects two features that change
  the same file, line or key.
- Simpler removal: **Remove from repository** is staged like a switch and
  needs no confirmation dialog or questions. Apply undoes it here, deletes the
  catalog entry, machine choices and its own source files, and publishes them
  itself; the agent only tidies leftover mentions in the documentation,
  without leaving the Customizations tab. It no longer undoes parts this
  machine never applied.
- What turning a customization off does on this machine is one compact choice
  instead of three options next to the remove button.
- The Customizations list keeps its scroll position and focus when a switch
  or a removal re-renders it, instead of jumping back to the top.
- Superwhisper dictations reach the panel. Superwhisper types into the
  window behind the panel, so a dictation only reached the clipboard; while
  the panel has the keyboard, it is now typed at the panel's cursor, in the
  focused field, the agent terminal or the composer.
- The README, the marketplace descriptions and `preview.png` present the
  per-machine switches, with synthetic Customizations, Machines and
  post-update screenshots.

## 0.2.2 — 2026-11-03

- Open links, such as GitHub in Settings and links in the conversation, with
  the desktop's browser. The panel hides first, because as a full-screen
  overlay it covered the browser and GTK's portal request had no window.
- Organize Settings like Omarchy's own panels: uppercase Repository, Agent,
  Existing customizations and About headings with their value on the right
  (repository, agent, version) and dividers between sections.
- Align the header icon's toggle knob with the center of the title's capital O.

## 0.2.1 — 2026-11-03

- Align the bar icon with the icons beside it: same size, line weight and
  center line as the bar's font glyphs, with the waiting dot following it.
- Draw the bar icon as crisply as those glyphs: tighter antialiasing and an
  origin snapped to the device pixel grid, so its edges and the toggle knob
  no longer look soft next to them.

## 0.2.0 — 2026-11-03

- New plugin icon in the bar, panel header and window: a toggle inside a sync
  loop that follows the bar colors, with a small dot while a reply is waiting.
- Add a **Customizations** tab with a switch per customization saved in the
  configuration repository, grouped by area, searchable and filterable by state.
  Flat rows with expandable details, colored state dots and quiet actions follow
  the active Omarchy theme, light or dark. Customizations are grouped by app,
  with programs to install or uninstall in their own list of simple switches.
  Choices are staged until **Apply** and saved per machine under `machines/`.
- Read customizations from a `features.toml` catalog. The panel applies and
  reverts files, lines, marked blocks, JSON/INI/TOML keys, MIME defaults, user
  services, system files and packages itself, with one password prompt, and
  hands judgment steps and conflicts with local edits to the agent.
- Turning a customization off returns it to the Omarchy default, keeps it as
  it is, or restores the earlier backup. Optional parts have their own switch.
- After an Omarchy update, mark the customizations whose Omarchy defaults
  changed, comparing with the previous package in pacman's cache. Show the
  changed values and files, with Keep mine, Use the new default and Adjust with
  the agent, and a Changed by Omarchy filter.
- **Remove from repository** undoes a customization here and asks the agent to
  delete it from the repository; other machines undo it on their next Sync from
  their own record, even after its files are gone.
- Update the plugin automatically from GitHub releases: check once a day, and
  while idle fast-forward a clean default-branch install to the latest release
  tag, never to unreleased commits. Settings shows the state, with Check now,
  Update now and an Update automatically switch.
- Turn Settings into a tab on the right, after Conversation and Customizations,
  with flat sections for the repository, agent, existing customizations and
  version; Escape returns to the previous tab.
- Move **Sync** from the header to the bottom of the Customizations tab, which
  shows how many updates are waiting. Opening the tab fetches the repository so
  the list is current, without applying anything; the local copy appears at
  once and the fetch runs in the background.
- With a catalog, **Sync** applies what is on for this machine without
  starting the agent unless needed. Repositories without a catalog keep the
  agent-led Sync; **Create catalog** asks the agent to convert them.
- Manage machines from the Customizations tab: list, rename, remove or create
  one, and link a reinstalled installation to its earlier machine or start it
  fresh. Sync waits until a new installation is linked. New and fresh machines
  install nothing until you choose: every customization starts as **New**, and
  a brand-new machine offers **Turn all on**.

## 0.1.13 — 2026-10-27

- Browse and search local conversation history, then resume a native Codex or
  Claude session with its repository, draft, images and queued work intact.
  Keep queues separate between conversations. Older archives without session
  IDs open with an explicit option to continue from their saved transcript.
- Give Settings a distinct gear icon and place a GitHub repository link beside
  the installed version.

- Paste clipboard images into native Codex and Claude prompts, with removable
  thumbnails. Keep images with queued messages, edits, immediate direction and
  local conversation records. Support image-only requests; retain drafts when
  an attachment is missing or the selected external agent cannot receive it.
- Keep the prompt cursor visible when typing, wrapping or navigating through
  text taller than the composer, without changing the panel's fixed size.
- Measure Markdown tables at their displayed width to remove blank space below
  the last row, while preserving wrapped cells and horizontal overflow scrolling.
- Update the pinned GitHub Actions checkout and Python setup dependencies.

## 0.1.12 — 2026-10-22

- Show the installed plugin version in small, muted text at the bottom-right
  of Settings, read directly from the installed manifest.

## 0.1.11 — 2026-10-22

- Automatically name new native Codex and Claude Code conversations
  **Settings Sync · <request>** in the agent's history. Use the original request
  or a short action name, without a model call or the plugin's full instructions.
- Keep names unchanged on follow-ups and resume, preserving user renames.
  If an older CLI cannot set the name, show a short notice and continue the task.
- Include the topic and agent in local conversation archive filenames, with
  unique suffixes to preserve multiple conversations archived within a second.

## 0.1.10 — 2026-10-21

- Clarify that configuration and sync cover the system, Omarchy apps and
  third-party apps. Include those apps in the existing-customization review.
- Show **Review existing customizations** directly in Settings, without a
  collapsed Extras section. Update translations, documentation and screenshots.

## 0.1.9 — 2026-10-21

- Explain the configure, save and sync workflow in the panel and documentation.
  Add **Settings → Extras → Review existing customizations** to ask the agent
  to find portable settings already on the machine and let the user choose
  which to save. Opening Settings never starts a scan.
- Show an agent at work in the marketplace preview and add a screenshot gallery
  to the README, including Settings and its optional customization review.
- Instruct Codex and Claude Code to ask through their native structured question
  tools so the panel receives clickable options without guessing from prose.
- Enable Codex's structured question tool in normal execution for new and
  resumed plugin threads, without changing the user's global configuration.
- Dismiss Codex question panels when the server resolves or cancels the request,
  clearing the waiting indicator without sending a duplicate answer.
- Cover structured question replies, cancellation and thread configuration with
  protocol and graphical regression tests.

## 0.1.8 — 2026-10-20

- Make alternatives in explicit conversation choice questions clickable for
  native Codex and Claude. Send the question and chosen answer immediately,
  preserving composer drafts and queued work. Ignore incomplete streaming
  options, older messages and repeated clicks. Structured question dialogs
  keep their existing behavior.
- Use an upload-style arrow for the queue's **Direct now / Send now** action.
- Keep initial requests and configuration context out of every external CLI's
  process arguments. Open the interactive CLI without a prompt and provide
  **Copy request** for manual paste and send, including the standalone terminal
  fallback. Native Codex/Claude continue sending requests over stdin.
- Cover conversation choices, native direction, external launch arguments,
  manual copying and launch failures with parser and graphical regression tests.

## 0.1.7 — 2026-10-20

- Move queued messages above the composer into bounded, scrollable one-line
  previews with direction/send, edit and remove icons. Edit restores the text
  and publication choice to the main composer, preserving existing drafts.
- Render Markdown tables, links, headings, lists, checklists, quotes and inline
  formatting with native GTK widgets. Support basic inline HTML without running
  scripts or fetching images. Bundle the pinned Mistune parser and its license.
- Increase the maximum panel height from 660 to 740 logical pixels, constrained
  by the monitor, and add a discreet jump-to-latest control when scrolled up.
- Hide the activity indicator while idle or waiting for input. Recreate its
  animation after unmapping to avoid GTK 4.24 leaving a paused spinner on reopen.

## 0.1.6 — Unreleased

- Show Stop as an icon immediately before Send/Queue only while a task runs.
- Align the footer's terminal control with the right edge of Send/Queue.
- Add a separate Claude permission selector for auto review, manual approval,
  accepting edits and planning. Apply it to new/resumed sessions and terminal
  handoffs, preserving each agent's selection independently.
- Make model refresh and the configuration repository's purpose explicit in
  the settings labels.

## 0.1.5 — Unreleased

- Restore the shared hover feedback on flat controls, including Sync, model
  refresh and the workspace terminal.
- Place model information and its refresh control first in Settings.
- Rename Create with agent to Create repository and explain that the entered
  address is saved for later synchronization.
- Align Stop with Send at the right edge and status text with the Push changes
  checkbox; keep the activity spinner after the status text.

## 0.1.4 — Unreleased

- Add a durable per-agent follow-up queue with review, pause/resume, edit and
  removal controls, available for all supported agents.
- Automatically dispatch native Codex/Claude follow-ups in order after a
  successful response; pause after Stop, failure, disconnection or application
  restart. Retain messages with unconfirmed delivery for manual review.
- Steer an active Codex turn with its expected turn ID. Redirect Claude by
  interrupting and continuing in the same process and conversation.
- Keep the composer available for embedded CLIs. Copy pending messages for
  manual paste into their native inputs, without sending terminal keystrokes
  or assuming that a permission prompt is a conversation input.
- Keep a single contextual Send/Queue button and show the queue count only
  when messages are pending. Put Direct now on each queued native message;
  Ctrl+Enter also sends immediately, and Shift+Enter inserts a newline.
- Place the terminal control to the left of Stop at the footer's right edge.
- Use a flat icon-and-text Sync action in the header instead of a close button.
  Keep the repository and model refresh information in Settings, remove the
  duplicate agent selector there and align the repository actions to full width.
- Follow the final laid-out line, preserve the reading position when scrolling
  up and replace edge shadows with a subtle elastic movement.
- Preserve Escape for native CLI controls when the embedded terminal has focus.
- Translate queue controls into Portuguese and Spanish.

## 0.1.3 — Unreleased

Prepare Omarchy Settings Sync for public distribution as a tool for synchronizing
configuration across multiple Omarchy installations.

- Rename the plugin and repository to Omarchy Settings Sync, preserving the
  permanent plugin ID, settings and conversation paths.
- Discover Claude models and supported effort levels from the installed CLI;
  add metadata adapters for OpenCode and Cursor.
- Keep agent, model, effort, composer and Stop controls at stable sizes.
- Integrate native Claude conversations, structured questions, tool permissions,
  interruption and session resume.
- Show a question indicator for pending Codex/Claude interactions.
- Allow companion terminals and viewing settings during active tasks.
- Match the standard bar icon spacing and remove right-click synchronization.
- Expose shell open, hide and toggle lifecycle support for the GTK panel.
- Keep the idle interface ready for 60 seconds and use D-Bus for fast reopening;
  defer VTE loading, pause hidden theme polling and close idle agents separately.
- Add public documentation, synthetic previews, contributor checks and CI.

## 0.1.2

- Show complete dropdown options and focus the message field when opening.

## 0.1.1

- Rename the panel to Omarchy Settings and start agents on demand.

## 0.1.0

- Add the bar panel, configuration repository workflow and local agent support.
