#!/usr/bin/env python3
"""GTK4 panel for native Codex/Claude conversations and Omarchy agent CLIs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import threading
import time

from ctypes import CDLL
CDLL("libgtk4-layer-shell.so")
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk4LayerShell", "1.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango
from gi.repository import Gtk4LayerShell as LayerShell
Vte = None  # Load the terminal library only when an external agent needs it.

from i18n import tr
from theme import Theme
from context import begin_task, finish_task
from conversation_names import conversation_name
from conversation_history import (ConversationHistory, SWITCH_ROLE, USER_ROLES, conversation_sessions,
                                  transcript_context, unseen_messages)
from datetime import datetime
from attachments import MAX_IMAGES, save_image, image_bytes, message_text
from catalog import MODEL_AGENTS, DISCOVERY_AGENTS, agent_executable, discover_models
from claude_client import ClaudeClient, PERMISSION_MODES as CLAUDE_PERMISSION_MODES
from outbox import Outbox
from chat_view import ChatView
from dictation import DictationInbox, spaced
import message_view
from message_view import MessageBody
from message_choices import async_answer, async_questions
from activity_indicator import ActivityIndicator
from applier import delegation, needs_agent, removal
from release import agent_request as release_request
from updater import AUTOMATIC, Updater, installed_version
import usage

RUNNING_VERSION = installed_version()  # The code in memory; the copy on disk may be newer after an update.
import checkout
from features import machine_name
from features_view import FeaturesPage, local_catalog, results_path

NATIVE_AGENTS = {"codex", "claude"}
# How the last task ended while the panel was hidden, for the bar icon.
FINISHED_STATES = {"done", "failed"}
DIRECTION_ICON = Gio.FileIcon.new(Gio.File.new_for_path(
    str(Path(__file__).with_name('icons') / 'direction-upload-symbolic.svg')))
APP_ICON_NAME = 'omarchy-settings-sync-symbolic'
APP_ICON = Gio.FileIcon.new(Gio.File.new_for_path(
    str(Path(__file__).with_name('icons') / f'{APP_ICON_NAME}.svg')))

from core import (
    AGENTS, ROOT, CodexClient, RpcError, cached_models, codex_defaults, default_agent, external_command,
    make_prompt, paths, private_write, publication_note, read_json, repository_url, terminal, workflow_digest,
    workflow_text,
)

EFFORT_LABELS = {
    "": tr('Default'), "none": tr('None'), "minimal": tr('Minimal'), "low": tr('Low'),
    "medium": tr('Medium'), "high": tr('High'), "xhigh": tr('Very high'), "max": tr('Maximum'), "ultra": "Ultra",
    "persistent": tr('Persistent'),
}


def ui(callback, *args):
    def invoke():
        callback(*args)
        return False
    GLib.idle_add(invoke)


def label(text="", css=None, selectable=False):
    widget = Gtk.Label(label=text, xalign=0, wrap=True, selectable=selectable)
    widget.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    if css:
        widget.add_css_class(css)
    return widget


def box(vertical=True, spacing=8):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                   spacing=spacing)


def question_fields(content, questions, preselect=False):
    """Options and a free answer for each question, as Codex and Claude ask them.

    Returns a reader of the answers (a list of values per question, or None
    after showing what is missing), the widget to focus, and the line where
    problems are shown."""
    fields = []
    first_input = None
    for q in questions:
        content.append(label(q["question"]))
        single = not q.get("multiSelect", False)
        entry = Gtk.Entry(visibility=not q.get("isSecret", False), placeholder_text=tr('Your answer…'))
        choices = []
        for option in q.get("options") or []:
            choice = Gtk.CheckButton(label=option["label"])
            if choices and single:
                choice.set_group(choices[0])
            choice.set_tooltip_text(option.get("description", ""))
            if single:
                choice.connect("toggled", lambda button, e=entry: e.set_text("") if button.get_active() else None)
            choices.append(choice)
            content.append(choice)
            if option.get("description"):
                content.append(label(option["description"], "muted"))
        def typed(field, options=choices):
            if field.get_text().strip():
                for option in options:
                    option.set_active(False)
        if single:
            entry.connect("changed", typed)
        if preselect and choices:
            choices[0].set_active(True)
        fields.append((entry, choices))
        content.append(entry)
        if first_input is None:
            first_input = choices[0] if choices else entry
    validation = label("", "muted")
    content.append(validation)
    def read():
        answers = []
        for entry, choices in fields:
            values = [choice.get_label() for choice in choices if choice.get_active()]
            if entry.get_text().strip():
                values.append(entry.get_text().strip())
            if not values:
                validation.set_text(tr('Answer each question before sending.'))
                return None
            answers.append(values)
        return answers
    return read, first_input, validation


def dropdown(values):
    widget = Gtk.DropDown.new_from_strings(values)
    widget.set_hexpand(True)
    widget.set_size_request(-1, 36)
    def make_factory(compact):
        factory = Gtk.SignalListItemFactory()
        def setup(_factory, item):
            item.set_child(Gtk.Label(
                xalign=0,
                ellipsize=Pango.EllipsizeMode.END if compact else Pango.EllipsizeMode.NONE,
                width_chars=1 if compact else -1,
                max_width_chars=1 if compact else -1,
                hexpand=True,
            ))
        def bind(_factory, item):
            text = item.get_item().get_string()
            item.get_child().set_text(text)
            item.get_child().set_tooltip_text(text)
        factory.connect("setup", setup)
        factory.connect("bind", bind)
        return factory
    # Keep the toolbar compact; size the open list for the complete option names.
    widget.set_factory(make_factory(True))
    widget.set_list_factory(make_factory(False))
    return widget


class Panel(Gtk.Box):
    """Keep setup and approvals inside the app, including under tiling WMs."""
    def __init__(self, owner, title):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.owner = owner
        self.on_close = self.destroy
        self.add_css_class("panel")
        for side in ("top", "bottom", "start", "end"):
            getattr(self, "set_margin_" + side)(12)
        header = box(False)
        heading = label(title, "title")
        heading.set_selectable(False)
        heading.set_hexpand(True)
        header.append(heading)
        close = Gtk.Button(icon_name="window-close-symbolic")
        close.connect("clicked", lambda *_: self.on_close())
        header.append(close)
        self.append(header)
        self.scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.append(self.scroll)

    def set_content(self, content):
        self.scroll.set_child(content)

    def present(self):
        self.owner.main_content.set_sensitive(False)
        self.owner.overlay.add_overlay(self)
        self.owner.panels.append(self)
        self.owner.update_buttons()
        self.grab_focus()

    def destroy(self):
        if self in self.owner.panels:
            self.owner.panels.remove(self)
            self.owner.overlay.remove_overlay(self)
        self.owner.main_content.set_sensitive(not self.owner.overlays())
        self.owner.update_buttons()


class TabPanel(Gtk.Box):
    """The Panel interface for a page shown as a tab, without an overlay card."""
    def __init__(self, owner, name):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.owner = owner
        self.name = name
        self.on_close = self.destroy
        self.previous = "chat"
        self.scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.append(self.scroll)
        for side in ("top", "bottom", "start", "end"):
            getattr(self, "set_margin_" + side)(14)

    def set_content(self, content):
        self.scroll.set_child(content)

    def present(self):
        pages = self.owner.pages
        current = pages.get_visible_child_name()
        self.previous = current if current in ("chat", "features") else "chat"
        stale = pages.get_child_by_name(self.name)
        if stale:
            pages.remove(stale)
        pages.add_named(self, self.name)
        self.owner.panels.append(self)  # Before the tab toggles, so setup() sees it is open.
        pages.set_visible_child_name(self.name)
        self.owner.tab_for(self.name).set_active(True)
        self.owner.update_buttons()

    def destroy(self, *, back=True):
        if self not in self.owner.panels:
            return
        self.owner.panels.remove(self)
        if back:
            self.owner.show_page(self.previous)
        self.owner.pages.remove(self)
        self.owner.update_buttons()


class SettingsWindow(Gtk.ApplicationWindow):
    def __init__(self, application):
        super().__init__(application=application, title="Omarchy Settings Sync")
        self.set_decorated(False)
        self.add_css_class("popup-host")
        LayerShell.init_for_window(self)
        LayerShell.set_namespace(self, "omarchy-agent-settings")
        LayerShell.set_layer(self, LayerShell.Layer.OVERLAY)
        LayerShell.set_exclusive_zone(self, -1)
        LayerShell.set_keyboard_mode(self, LayerShell.KeyboardMode.EXCLUSIVE)
        for edge in (LayerShell.Edge.TOP, LayerShell.Edge.BOTTOM, LayerShell.Edge.LEFT, LayerShell.Edge.RIGHT):
            LayerShell.set_anchor(self, edge, True)
        self.popup_bounds = (0, 0, 560, 640)
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(
            str(Path(__file__).with_name('icons')))
        self.set_icon_name(APP_ICON_NAME)
        self.locations = paths()
        self.settings_file = self.locations["config"] / "settings.json"
        self.settings = read_json(self.settings_file, {})
        self.history = ConversationHistory(self.locations['state'])
        self.history_ids = self.settings.get('history_ids', {})
        self.history_id = None
        self.history_panel = None
        self.replay_context = []
        # The native session of each agent that has taken part in this conversation.
        self.sessions = {}
        self.opening_conversation = False
        # Native sessions that already received the plugin's procedure, by its digest.
        self.workflow_file = self.locations["state"] / "workflow-sessions.json"
        self.workflow_sessions = read_json(self.workflow_file, {})
        if not isinstance(self.workflow_sessions, dict):
            self.workflow_sessions = {}
        self.workflow_pending = None
        # The local context and saved customizations list each session received, by digest.
        self.prompt_file = self.locations["state"] / "prompt-sessions.json"
        self.prompt_sessions = read_json(self.prompt_file, {})
        if not isinstance(self.prompt_sessions, dict):
            self.prompt_sessions = {}
        self.prompt_pending = None
        # Codex reports tokens as running totals; this adds up each turn.
        self.codex_meter = usage.CodexMeter()
        self.client = None
        self.client_epoch = 0
        self.closing_clients = []
        self.idle_timer = None
        self.ready = False
        self.busy = False
        self.thread_ids = self.settings.get("thread_ids", {})
        self.thread_ids.setdefault("codex", self.settings.get("thread_id"))
        self.thread_id = None
        self.thread_loaded = False
        self.turn_id = None
        # What the running task was told about pushing. Messages sent into it
        # carry their own choice only when it differs (see steer).
        self.turn_publish = None
        # Whether every message in the running task allowed pushing. A question
        # the agent asks may be about any of them, so its answer may push only
        # when none of them was local-only.
        self.turn_consent = None
        self.outbox = Outbox(self.locations["state"] / "outbox.json")
        self.queue_paused = bool(self.outbox.entries)
        self.draft_images = []
        self.image_pastes = 0
        self.cursor_scroll_id = None
        self.delivery_pending = False
        self.redirect_entry = None
        self.stopping = False
        self.models = cached_models()
        self.codex_model_missing = False
        self.executables = {agent: agent_executable(agent) for agent in AGENTS}
        self.catalog_file = self.locations["state"] / "model-catalog.json"
        self.catalogs = read_json(self.catalog_file, {})
        self.catalog_pending = set()
        self.catalog_attempted = set()
        self.catalog_errors = set()
        self.selected_agent = None
        self.changing_controls = False
        self.model_values = [""]
        self.effort_values = [""]
        self.cards = {}
        self.message_entries = {}
        self.reply_body = None
        self.tool_items = {}
        self.panels = []
        self.setup_panel = None
        self.messages = []
        self.question_windows = {}
        self.attention_file = self.locations["state"] / "attention.json"
        self.attention_waiting = False
        self.attention_opened = False
        self.attention_updated = 0
        # A task that ended while the panel was hidden stays marked on the bar
        # icon until the panel is shown, even if this process quits meanwhile.
        previous = read_json(self.attention_file, {})
        self.attention_finished = previous.get("finished") if isinstance(previous, dict) else ""
        if self.attention_finished not in FINISHED_STATES:
            self.attention_finished = ""
        self.monitor_name = ""
        self.placement = []
        self.terminal_pid = None
        self.last_prompt = ""
        self.external_prompt = ""
        self.active_task = None
        self.session_file = self.locations["state"] / "conversation.json"
        self._build()
        self.theme = Theme(self)
        self.theme_timer = GLib.timeout_add_seconds(2, self.refresh_theme)
        self.attention_timer = GLib.timeout_add_seconds(10, self.update_attention)
        message_view.LINK_OPENER = self.open_link
        self.updater = Updater(self.locations["state"] / "update.json")
        self.update_checking = False
        self.hidden_by_bar = False
        if application.get_application_id() == "org.omarchy.AgentSettings":
            # Only the real panel talks to GitHub; tests and screenshots use other IDs.
            GLib.timeout_add_seconds(5, self.check_updates)
        self.update_attention(force=True)
        self.connect("notify::visible", lambda *_: self.update_attention(force=True))
        self.connect("notify::visible", lambda *_: self.get_visible() and setattr(self, "hidden_by_bar", False))
        self.dictation = DictationInbox(self.insert_dictation)
        self.connect("notify::visible", lambda *_: self.dictation.watch(self.get_visible()))
        self.connect("close-request", self.close_window)
        self.connect("map", self.focus_content)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.popup_key)
        self.add_controller(keys)
        clicks = Gtk.GestureClick()
        clicks.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        clicks.connect("pressed", self.popup_click)
        self.add_controller(clicks)
        self.place_popup()
        self.agent_changed()
        if not self.settings.get("repository"):
            GLib.idle_add(self.setup)

    def _build(self):
        provider = Gtk.CssProvider()
        provider.load_from_data(b"""
            .title { font-size: 23px; font-weight: 700; }
            .muted { opacity: .68; }
            .message { padding: 14px; border-radius: 12px; background: alpha(@theme_fg_color, .055); }
            .user-message { background: alpha(@accent_bg_color, .14); }
            .card-role { font-size: 11px; font-weight: bold; opacity: .6; }
            .toolbar { padding: 12px; border-radius: 12px; background: alpha(@theme_fg_color, .04); }
            .composer { padding: 10px; border-radius: 10px; background: alpha(@theme_fg_color, .04); }
            textview, textview text { background: transparent; }
            .status { font-size: 12px; }
            .panel { background: @theme_bg_color; padding: 16px; border-radius: 12px; }
        """)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self.popup_card = box(spacing=0)
        self.popup_card.add_css_class("popup-card")
        header = box(False, 10)
        header.add_css_class("popup-header")
        icon = Gtk.Image.new_from_gicon(APP_ICON)
        icon.set_pixel_size(26)
        header.append(icon)
        title = label("Omarchy Settings Sync", "title")
        title.set_selectable(False)
        title.set_hexpand(True)
        header.append(title)
        self.header_icon, self.header_title = icon, title
        self.history_button = Gtk.Button(icon_name='document-open-recent-symbolic', tooltip_text=tr('Conversation history'))
        self.history_button.update_property([Gtk.AccessibleProperty.LABEL], [tr('Conversation history')])
        self.history_button.connect('clicked', lambda *_: self.show_history())
        header.append(self.history_button)
        self.new_button = Gtk.Button(icon_name="list-add-symbolic", tooltip_text=tr('New chat'))
        self.new_button.connect("clicked", lambda *_: self.start_new_chat())
        header.append(self.new_button)
        self.popup_card.append(header)
        tabs = box(False, 0)
        tabs.add_css_class("view-tabs")
        self.chat_tab = Gtk.ToggleButton(label=tr('Conversation'), active=True)
        self.features_tab = Gtk.ToggleButton(label=tr('Customizations'), group=self.chat_tab)
        for name, tab in (("chat", self.chat_tab), ("features", self.features_tab)):
            tab.connect("toggled", lambda widget, page=name: widget.get_active() and self.show_page(page))
            tabs.append(tab)
        tabs.append(Gtk.Box(hexpand=True))
        # Settings is about the plugin itself, so it sits apart on the right.
        self.settings_tab = Gtk.ToggleButton(label=tr('Settings'), group=self.chat_tab)
        self.settings_tab.connect("toggled", lambda widget: widget.get_active() and self.setup())
        tabs.append(self.settings_tab)
        self.popup_card.append(tabs)
        outer = box(spacing=10)
        for side in ("top", "bottom", "start", "end"):
            getattr(outer, "set_margin_" + side)(14)
        self.pages = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120)
        self.pages.add_named(outer, "chat")
        self.features_page = FeaturesPage(self)
        self.pages.add_named(self.features_page, "features")
        self.sync_button = self.features_page.sync_button  # Sync lives in the Customizations tab.
        self.features_pending = False
        self.main_content = self.pages
        self.overlay = Gtk.Overlay(child=self.pages)
        self.overlay.set_vexpand(True)
        self.popup_card.append(self.overlay)
        self.popup_canvas = Gtk.Fixed()
        self.popup_canvas.put(self.popup_card, 0, 0)
        self.set_child(self.popup_canvas)
        controls = Gtk.Grid(column_spacing=10, column_homogeneous=True)
        self.controls = controls
        controls.add_css_class("toolbar")
        self.agent_ids = list(AGENTS)
        self.agent_select = dropdown([AGENTS[a] + ("" if self.executables[a] else tr(' · unavailable')) for a in self.agent_ids])
        current = self.settings.get("agent", default_agent())
        self.agent_select.set_selected(self.agent_ids.index(current) if current in self.agent_ids else 0)
        self.agent_select.connect("notify::selected", lambda *_: self.agent_changed())
        controls.attach(self.control(tr('Agent'), self.agent_select, expand=True), 0, 0, 1, 1)
        self.model_select = dropdown([tr('Default')])
        self.model_select.connect("notify::selected", lambda *_: self.model_changed())
        controls.attach(self.control(tr('Model'), self.model_select, expand=True), 1, 0, 1, 1)
        self.effort_select = dropdown([tr('Default')])
        self.effort_select.connect("notify::selected", lambda *_: self.remember_selection())
        controls.attach(self.control(tr('Effort'), self.effort_select, expand=True), 2, 0, 1, 1)
        outer.append(controls)
        self.model_info = box(False, 8)
        self.model_hint = label("", "muted")
        self.model_hint.set_wrap(False)
        self.model_hint.set_ellipsize(Pango.EllipsizeMode.END)
        self.model_hint.set_max_width_chars(1)
        self.model_hint.set_hexpand(True)
        self.model_info.append(self.model_hint)
        self.refresh_models_button = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text=tr('Refresh models'))
        self.refresh_models_button.add_css_class("flat")
        self.refresh_models_button.connect("clicked", lambda *_: self.refresh_catalog(force=True))
        self.model_info.append(self.refresh_models_button)
        self.content = Gtk.Stack()
        self.content.set_vexpand(True)
        self.content.set_hhomogeneous(False)
        self.content.set_vhomogeneous(False)
        self.scroll = ChatView()
        self.transcript = self.scroll.messages
        self.chat_overlay = Gtk.Overlay(child=self.scroll)
        self.latest_button = Gtk.Button(icon_name='go-bottom-symbolic', tooltip_text=tr('Jump to latest'),
                                        halign=Gtk.Align.END, valign=Gtk.Align.END, visible=False)
        self.latest_button.add_css_class('scroll-latest')
        self.latest_button.set_margin_end(12)
        self.latest_button.set_margin_bottom(12)
        self.latest_button.update_property([Gtk.AccessibleProperty.LABEL], [tr('Jump to latest')])
        self.latest_button.connect('clicked', lambda *_: self.scroll.to_end(force=True))
        self.chat_overlay.add_overlay(self.latest_button)
        adjustment = self.scroll.get_vadjustment()
        adjustment.connect('changed', self.update_latest_button)
        adjustment.connect('value-changed', self.update_latest_button)
        self.content.add_named(self.chat_overlay, "chat")
        empty = box(spacing=10)
        empty.set_valign(Gtk.Align.CENTER)
        empty.set_halign(Gtk.Align.FILL)
        self.empty_title = label("", "empty-title")
        self.empty_title.set_justify(Gtk.Justification.CENTER)
        self.empty_title.set_xalign(.5)
        self.empty_description = label("", "muted")
        self.empty_description.set_justify(Gtk.Justification.CENTER)
        self.empty_description.set_xalign(.5)
        self.empty_description.set_max_width_chars(30)
        empty.append(self.empty_title)
        empty.append(self.empty_description)
        self.content.add_named(empty, "empty")
        self.vte = None
        outer.append(self.content)
        self.external_prompt_area = box(spacing=4)
        self.external_prompt_area.append(label(tr('Copy the request, then paste it into the agent input and send.'), 'muted'))
        self.copy_request_button = Gtk.Button(label=tr('Copy request'), halign=Gtk.Align.START)
        self.copy_request_button.connect('clicked', lambda *_: self.copy_to_terminal(self.external_prompt)
                                         if self.external_prompt else None)
        self.external_prompt_area.append(self.copy_request_button)
        self.external_prompt_area.set_visible(False)
        outer.append(self.external_prompt_area)
        self.queue_area = box(spacing=2)
        self.queue_area.add_css_class('queue-area')
        queue_header = box(False, 6)
        self.queue_count = Gtk.Label(xalign=0, hexpand=True)
        self.queue_count.add_css_class('muted')
        queue_header.append(self.queue_count)
        self.queue_toggle = self.queue_action('media-playback-pause-symbolic', tr('Pause queue'),
                                              lambda *_: self.toggle_queue())
        queue_header.append(self.queue_toggle)
        self.queue_area.append(queue_header)
        self.queue_list = box(spacing=2)
        self.queue_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                               max_content_height=96, propagate_natural_height=True)
        self.queue_scroll.set_child(self.queue_list)
        self.queue_area.append(self.queue_scroll)
        outer.append(self.queue_area)
        self.input_area = box(spacing=8)
        self.input_area.add_css_class("composer")
        self.input = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.input.set_top_margin(8)
        self.input.set_left_margin(8)
        input_scroll = Gtk.ScrolledWindow(min_content_height=76, max_content_height=76,
                                         hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.input.set_bottom_margin(8)
        self.input.set_right_margin(8)
        input_scroll.set_child(self.input)
        self.input_scroll = input_scroll
        input_overlay = Gtk.Overlay(child=input_scroll)
        self.placeholder = label(tr("Change your system…"), "muted")
        self.placeholder.set_halign(Gtk.Align.START)
        self.placeholder.set_valign(Gtk.Align.START)
        self.placeholder.set_margin_start(8)
        self.placeholder.set_margin_top(8)
        self.placeholder.set_can_target(False)
        self.placeholder.set_wrap(False)
        self.placeholder.set_ellipsize(Pango.EllipsizeMode.END)
        input_overlay.add_overlay(self.placeholder)
        self.input.get_buffer().connect("changed", lambda b: self.placeholder.set_visible(b.get_char_count() == 0))
        self.input.get_buffer().connect('changed', lambda _: self.follow_cursor())
        self.input.get_buffer().connect('mark-set', lambda buffer, _location, mark:
                                       self.follow_cursor() if mark == buffer.get_insert() else None)
        self.input_area.append(input_overlay)
        self.image_strip = box(False, 6)
        self.image_strip.set_visible(False)
        self.input_area.append(self.image_strip)
        self.input.connect('paste-clipboard', self.paste_image)
        self.input.set_tooltip_text(tr("Change your system…"))
        composer_keys = Gtk.EventControllerKey()
        composer_keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        composer_keys.connect("key-pressed", self.composer_key)
        self.input.add_controller(composer_keys)
        row = box(False, 8)
        self.publish = Gtk.CheckButton(label=tr('Push changes'))
        self.publish.set_active(self.settings.get("publish", True))
        self.publish.set_hexpand(True)
        row.append(self.publish)
        self.stop_button = Gtk.Button(icon_name="media-playback-stop-symbolic",
                                      tooltip_text=tr('Stop'), sensitive=False, visible=False)
        self.stop_button.add_css_class("flat")
        self.stop_button.set_size_request(36, 36)
        self.stop_button.update_property([Gtk.AccessibleProperty.LABEL], [tr('Stop')])
        self.stop_button.connect("clicked", lambda *_: self.stop())
        row.append(self.stop_button)
        self.send_button = Gtk.Button(label=tr('Send'))
        self.send_button.add_css_class("suggested-action")
        self.send_button.set_size_request(104, 36)
        self.send_button.connect("clicked", lambda *_: self.send())
        row.append(self.send_button)
        self.input_area.append(row)
        outer.append(self.input_area)
        bottom = box(False, 8)
        bottom.add_css_class("composer-footer")
        self.spinner = ActivityIndicator()
        self.spinner.set_tooltip_text(tr('Working…'))
        self.spinner.set_size_request(16, 16)
        self.status = label(tr('Ready'), "status")
        self.status.set_margin_start(4)  # Match the checkbox's internal leading inset.
        self.status.set_wrap(False)
        self.status.set_ellipsize(Pango.EllipsizeMode.END)
        self.status.set_max_width_chars(1)
        self.status.connect("notify::label", lambda *_: self.status.set_tooltip_text(self.status.get_text()))
        self.status.set_hexpand(True)
        bottom.append(self.status)
        bottom.append(self.spinner)
        self.terminal_button = Gtk.Button(icon_name="utilities-terminal-symbolic", tooltip_text=tr('Open workspace terminal'))
        self.terminal_button.add_css_class("flat")
        self.terminal_button.set_size_request(36, 36)
        self.terminal_button.connect("clicked", lambda *_: self.open_terminal())
        bottom.append(self.terminal_button)
        outer.append(bottom)

    def control(self, title, widget, expand=False):
        container = box(spacing=4)
        container.set_hexpand(expand)
        heading = label(title, "muted")
        heading.set_wrap(False)
        container.append(heading)
        container.append(widget)
        return container

    def place_popup(self, monitor_name="", anchor_x=None, edge="top", bar_size=26):
        monitors = Gdk.Display.get_default().get_monitors()
        monitor = next((monitors.get_item(i) for i in range(monitors.get_n_items())
                        if monitors.get_item(i).get_connector() == monitor_name), None)
        if monitor is None:
            monitor = monitors.get_item(0)
        LayerShell.set_monitor(self, monitor)
        self.monitor_name = monitor.get_connector() or ""
        geometry = monitor.get_geometry()
        width = min(560, max(320, geometry.width - 10))
        height = min(740, max(300, geometry.height - bar_size - 10))
        margin = 5
        x = geometry.width - width - margin if anchor_x is None else max(margin, min(anchor_x - width / 2, geometry.width - width - margin))
        y = bar_size + margin
        if edge == "bottom":
            y = geometry.height - height - bar_size - margin
        elif edge in ("left", "right"):
            x = bar_size + margin if edge == "left" else geometry.width - width - bar_size - margin
            y = margin
        self.popup_bounds = (x, y, width, height)
        # Where the bar asked for the panel, to show a relaunched panel there too.
        self.placement = [f"--monitor={self.monitor_name}", f"--edge={edge}", f"--bar-size={bar_size}"]
        if anchor_x is not None:
            self.placement.append(f"--anchor-x={anchor_x}")
        self.popup_card.set_size_request(width, height)
        self.popup_canvas.move(self.popup_card, x, y)
        self.update_attention(force=True)

    def align_header_icon(self):
        """Put the icon's centre, its toggle knob, on the centre line of the title's capital O.

        Boxes centre the label's whole line box, which includes room for
        descenders, so a capital letter's centre sits above it."""
        layout = self.header_title.create_pango_layout("O")
        ink, logical = layout.get_pixel_extents()
        lift = logical.height / 2 - (ink.y + ink.height / 2)
        self.header_icon.set_margin_bottom(max(0, round(2 * lift)))
        return False

    def focus_content(self, *_):
        if self.idle_timer is not None:
            GLib.source_remove(self.idle_timer)
            self.idle_timer = None
        self.theme.refresh()
        self.align_header_icon()
        if not self.panels:
            target = self.vte if self.terminal_pid and self.vte else self.input
            target.grab_focus()

    def insert_dictation(self, text):
        """Type a Superwhisper dictation at the panel's cursor (see dictation.py).

        The focused field takes it; with nothing editable focused, the composer
        does when it is on screen. Elsewhere the text stays on the clipboard."""
        if not self.is_active():
            return False  # Another surface has the keyboard; the dictation was not for the panel.
        widget = self.get_focus()
        if widget is not None and widget is self.vte:
            widget.paste_text(text)
            return True
        if isinstance(widget, Gtk.Text) and not widget.get_visibility():
            return False  # Never type a dictation into a secret answer.
        if isinstance(widget, Gtk.Editable) and widget.get_editable():
            widget.delete_selection()
            position = widget.get_position()
            text = spaced(text, widget.get_chars(position - 1, position) if position else "",
                          widget.get_chars(position, position + 1))
            widget.set_position(widget.insert_text(text, position))
            return True
        if not (isinstance(widget, Gtk.TextView) and widget.get_editable()):
            if not (self.input.get_mapped() and self.input.is_sensitive()):
                return False
            widget = self.input
            widget.grab_focus()
        buffer = widget.get_buffer()
        buffer.begin_user_action()
        buffer.delete_selection(True, True)
        cursor = buffer.get_iter_at_mark(buffer.get_insert())
        before, after = cursor.copy(), cursor.copy()
        before.backward_char()
        after.forward_char()
        buffer.insert_at_cursor(spaced(text, buffer.get_text(before, cursor, True),
                                       buffer.get_text(cursor, after, True)))
        buffer.end_user_action()
        return True

    def popup_key(self, _controller, key, _code, _state):
        if key == Gdk.KEY_Escape:
            if self.panels:
                self.panels[-1].on_close()
                return True
            if self.pages.get_visible_child_name() == "features" and self.features_page.showing_machines:
                self.features_page.hide_machines()
                return True
            # Escape closes a selector before it closes the whole panel.
            def close_popover(widget):
                child = widget.get_first_child()
                while child:
                    if isinstance(child, Gtk.Popover) and child.get_visible():
                        child.popdown()
                        return True
                    if close_popover(child):
                        return True
                    child = child.get_next_sibling()
                return False
            if close_popover(self.popup_card):
                return True
            if self.terminal_pid and self.vte and self.vte.has_focus():
                # Escape is also a native agent interrupt/edit key.
                return False
            self.dismiss()
            return True
        return False

    def popup_click(self, gesture, _count, x, y):
        left, top, width, height = self.popup_bounds
        if not (left <= x <= left + width and top <= y <= top + height):
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self.dismiss()

    def open_link(self, uri):
        """Open a link with the desktop's handler. The panel covers the whole screen
        as an overlay layer, so it is hidden first; otherwise the browser would open
        behind it, and GTK's portal request has no parent window to attach to."""
        self.dismiss()
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except GLib.Error:
            try:
                subprocess.Popen(["xdg-open", uri], start_new_session=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError as error:
                self.status.set_text(str(error))
        return True

    def dismiss(self):
        self.save_conversation()
        self.save_settings()
        self.set_visible(False)
        self.quit_if_idle()

    def check_updates(self, force=False, install=None, restart=False):
        """Daily release check. It installs only when asked, by Update now or by
        the opt-in Update automatically switch, and only while idle; the new
        code loads on the next start.

        With restart, as from the Settings buttons, a version installed while
        nothing runs replaces this panel at once and reopens Settings."""
        if self.update_checking or not (force or self.updater.due()):
            return False
        idle = not (self.busy or self.terminal_pid or self.delivery_pending)
        install = idle and (self.settings.get("auto_update", AUTOMATIC) if install is None else install)
        self.update_checking = True
        self.hidden_by_bar = False
        shown = self.get_visible()
        def done(_state):
            self.update_checking = False
            # Omarchy reloads the bar widget when the plugin's files change, and
            # the old widget closes the panel. Bring it back in the new version.
            reopen = shown and ((restart and self.get_visible()) or self.hidden_by_bar)
            if reopen and self.update_waiting() and self.restartable():
                self.relaunch(*(["--settings"] if restart else []))
                return
            if self.setup_panel in self.panels:
                self.refresh_update_status()
            self.quit_if_idle()
        def failed(message):
            self.update_checking = False
            self.status.set_text(message)
        self.worker(lambda: self.updater.check(install=install), done, failed)
        if self.setup_panel in self.panels:
            self.refresh_update_status()
        return False

    def update_status(self):
        state = self.updater.state
        on_disk = installed_version()
        release = self.updater.available()
        if self.update_checking:
            return tr('Checking for updates…')
        if self.update_waiting():
            return tr('Version {version} is installed and starts the next time you open the panel.', version=on_disk)
        if release:
            reason = {"branch": tr('This copy is on a test branch; switch it to main to update.'),
                      "modified": tr('The installed copy has local edits.'),
                      "not-git": tr('Update it with omarchy plugin update.')}.get(state.get("blocked"), "")
            return " ".join(filter(None, [tr('Version {version} is available.', version=release["version"]), reason]))
        if state.get("error"):
            return tr('Could not check for updates: {problem}', problem=state["error"])
        if state.get("checked"):
            return tr('Up to date · checked {time}', time=time.strftime('%d/%m %H:%M', time.localtime(state["checked"])))
        return ""

    def refresh_update_status(self):
        if getattr(self, "update_label", None):
            self.update_label.set_text(self.update_status())
            self.update_label.set_visible(bool(self.update_label.get_text()))
        if getattr(self, "update_now", None):
            release = self.updater.available()
            self.update_now.set_visible(bool(release) and not self.updater.state.get("blocked") and not self.update_checking)

    def quit_if_idle(self):
        if self.get_visible() or self.busy or self.terminal_pid or self.question_windows or self.delivery_pending:
            return False
        self.close_client(background=True)
        if self.update_waiting() and not self.update_checking:
            # Staying warm would reopen the old code; the next open starts the new version.
            self.get_application().quit()
        elif self.idle_timer is None:
            self.idle_timer = GLib.timeout_add_seconds(60, self.expire_idle)
        return False

    def update_waiting(self):
        """A newer version is installed on disk than the one this process runs."""
        on_disk = installed_version()
        return bool(on_disk) and on_disk != RUNNING_VERSION

    def restartable(self):
        return not (self.busy or self.terminal_pid or self.question_windows or self.delivery_pending
                    or self.image_pastes)

    def relaunch(self, *arguments):
        """Replace this process with the version on disk, shown where this panel was.

        The new process starts once this one has exited, so that it owns the
        application name instead of handing the request back to this one."""
        self.save_conversation()
        self.save_settings()
        command = [str(Path(__file__).with_name("launch.sh")), *self.placement, *arguments]
        wait = 'for _ in $(seq 100); do kill -0 "$0" 2>/dev/null || break; sleep 0.1; done; exec bash "$@"'
        try:
            subprocess.Popen(["bash", "-c", wait, str(os.getpid()), *command], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as error:
            self.status.set_text(str(error))
            return False
        self.close_client()
        self.set_visible(False)
        self.get_application().quit()
        return True

    def expire_idle(self):
        self.idle_timer = None
        if not (self.get_visible() or self.busy or self.terminal_pid or self.question_windows or self.delivery_pending):
            self.get_application().quit()
        return False

    def refresh_theme(self):
        if self.get_visible():
            self.theme.refresh()
        return True

    def agent(self):
        return self.agent_ids[self.agent_select.get_selected()]

    def selection(self):
        index = self.model_select.get_selected()
        model = self.model_values[index] if index < len(self.model_values) else ""
        index = self.effort_select.get_selected()
        effort = self.effort_values[index] if index < len(self.effort_values) else ""
        return model or "", effort

    def remember_selection(self):
        if self.changing_controls or self.selected_agent is None:
            return
        index = self.model_select.get_selected()
        if index >= len(self.model_values) or self.model_values[index] is None:
            return
        model, effort = self.selection()
        if self.selected_agent == "codex" and self.codex_model_missing:
            # A placeholder has no effort choices. Don't save its blank value
            # over the user's preference while the catalog is unavailable.
            saved = self.settings.get("selections", {}).get("codex", {})
            if saved.get("model", model) == model:
                return
        self.settings.setdefault("selections", {})[self.selected_agent] = {"model": model, "effort": effort}

    def save_settings(self):
        self.remember_selection()
        self.thread_ids[self.agent()] = self.thread_id
        self.settings.update(agent=self.agent(), publish=self.publish.get_active(),
                             thread_id=self.thread_ids.get("codex"), thread_ids=self.thread_ids, history_ids=self.history_ids)
        private_write(self.settings_file, self.settings)

    def agent_changed(self):
        """Another agent answers from now on; the conversation on screen stays.

        At startup the panel shows the selected agent's current conversation."""
        if not hasattr(self, "content"):
            return
        self.remember_selection()
        previous, agent = self.selected_agent, self.agent()
        if previous != agent:
            if previous:
                self.thread_ids[previous] = self.thread_id
                self.save_conversation()
            self.close_client()
            self.session_file = self.session_path(agent)
            if previous is None:
                self.load_current_conversation(agent)
            self.selected_agent = agent
        # Before saving anything: the selectors must show this agent's choices.
        self.render_models()
        if previous != agent:
            if previous and not self.opening_conversation:
                self.continue_with(previous, agent)
            self.queue_paused = bool(self.current_queue())
        self.show_idle_content()
        self.status.set_text(tr('Ready · ') + AGENTS[agent])
        self.update_buttons()
        self.refresh_catalog()

    def session_path(self, agent):
        return self.locations["state"] / ("conversation.json" if agent == "codex" else "conversation-" + agent + ".json")

    def load_current_conversation(self, agent):
        self.thread_id = self.thread_ids.get(agent)
        self.history_id = self.history_ids.get(agent)
        record = self.history.get(self.history_id)
        self.replay_context = record.get('replay_context', []) if record else []
        self.sessions = conversation_sessions(record)
        if self.thread_id and agent in NATIVE_AGENTS:
            self.sessions[agent] = self.thread_id
        if record and record.get('repository'):
            self.settings.update(repository=record['repository'], branch=record.get('branch', ''))
        self.restore_draft(record.get('draft', {}) if record else {})
        self.clear_transcript()
        for message in read_json(self.session_file, [])[-100:]:
            self.add_message(message["role"], message["text"], save=False, agent=message.get('agent') or agent,
                             choices_answered=message.get('choices_answered', False), images=message.get('images', []),
                             publish=message.get('publish', False))

    def continue_with(self, previous, agent):
        """Hand the conversation to another agent, with its draft and queued messages.

        An agent that already took part resumes its own session and first reads
        what it missed; one new to the conversation starts a session that reads
        the transcript so far. Its next request carries that text."""
        if self.thread_id and previous in NATIVE_AGENTS:
            self.sessions[previous] = self.thread_id
        resumed = agent in NATIVE_AGENTS and bool(self.sessions.get(agent))
        self.thread_id = self.sessions[agent] if resumed else None
        self.thread_ids[agent] = self.thread_id
        self.thread_loaded = False
        self.outbox.follow(self.history_id, previous, agent, self.thread_id)
        if self.history_id:
            self.history_ids[agent] = self.history_id
        else:
            self.history_ids.pop(agent, None)
        names = self.settings.setdefault('conversation_names', {})
        title = self.conversation_title()
        if title:
            names[agent] = {'thread_id': self.thread_id, 'name': title}
        else:
            names.pop(agent, None)
        self.mark_switch(agent)
        self.replay_context = unseen_messages(self.messages, agent, resumed)
        self.save_conversation()
        self.save_settings()

    def mark_switch(self, agent):
        """Show where another agent takes over. Switching back before anything was said leaves no mark."""
        while self.messages and self.messages[-1]['role'] == SWITCH_ROLE:
            self.messages.pop()
            self.transcript.remove(self.transcript.get_last_child())
        last = next((m.get('agent') for m in reversed(self.messages) if m.get('agent')), None)
        if self.messages and last != agent:
            self.add_message(SWITCH_ROLE, AGENTS[agent], save=False, agent=agent)

    def conversation_title(self):
        """The name this conversation already has, for an agent that joins it.

        A conversation is named after its first request, so it has none before that."""
        if not any(m['role'] in USER_ROLES for m in self.messages):
            return None
        record = self.history.index.get(self.history_id) if self.history_id else None
        return record.get('name') if isinstance(record, dict) else None

    def show_idle_content(self):
        if self.terminal_pid:
            self.content.set_visible_child_name("terminal")
        elif self.messages:
            # Also for a terminal agent: its request continues this conversation.
            self.content.set_visible_child_name("chat")
        else:
            self.empty_title.set_text(AGENTS[self.agent()])
            self.empty_description.set_text(
                tr('Describe a change to your system or apps. Save it to your repository and sync your other Omarchy machines.') if self.executables[self.agent()]
                else tr('Install {agent} from the Omarchy agent menu.', agent=AGENTS[self.agent()]))
            self.content.set_visible_child_name("empty")

    def agent_models(self):
        if self.agent() == "codex":
            return self.models
        return self.catalogs.get(self.agent(), {}).get("models", [])

    def render_models(self):
        self.changing_controls = True
        rows = self.agent_models()
        default = next((m for m in rows if not m["model"]), {})
        self.visible_models = [default] + [m for m in rows if m["model"]]
        self.model_values = [""] + [m["model"] for m in self.visible_models[1:]]
        names = [tr('Default')] + [m["displayName"] for m in self.visible_models[1:]]
        saved = self.settings.get("selections", {}).get(self.agent(), {})
        defaults = codex_defaults() if self.agent() == "codex" else {}
        selected = saved.get("model", defaults.get("model", ""))
        if selected and selected not in self.model_values:
            self.model_values.append(selected)
            self.visible_models.append({"model": selected, "displayName": selected})
            names.append(selected)
        if self.agent() in MODEL_AGENTS:
            self.model_values.append(None)
            names.append(tr('Custom model…'))
        self.model_select.set_model(Gtk.StringList.new(names))
        self.model_select.set_selected(self.model_values.index(selected) if selected in self.model_values else 0)
        self.changing_controls = False
        self.model_changed()
        self.update_model_hint()

    def update_models(self, models):
        self.remember_selection()
        self.models = models
        if self.agent() == "codex":
            self.render_models()

    def model_changed(self):
        if self.changing_controls or not hasattr(self, "effort_select") or not hasattr(self, "visible_models"):
            return
        index = self.model_select.get_selected()
        if index >= len(self.model_values):
            return
        if self.model_values[index] is None:
            self.custom_model()
            return
        model = self.visible_models[index] if index < len(self.visible_models) else {}
        defaults = codex_defaults() if self.agent() == "codex" else {}
        if self.agent() == "codex":
            configured = defaults.get("model", "")
            if not model:
                if configured:
                    model = next((m for m in self.models if m["model"] == configured), {})
                else:
                    model = next((m for m in self.models if m.get("isDefault")), {})
            self.codex_model_missing = not self.models or (
                bool(self.model_values[index] or configured) and "supportedReasoningEfforts" not in model)
        values = [""] + [e.get("reasoningEffort", e.get("effort")) for e in model.get("supportedReasoningEfforts", [])]
        saved = self.settings.get("selections", {}).get(self.agent(), {})
        desired = saved.get("effort", defaults.get("model_reasoning_effort", ""))
        self.changing_controls = True
        self.set_efforts(values, desired)
        self.changing_controls = False
        self.model_select.set_tooltip_text(model.get("description") or model.get("displayName") or tr('Default'))
        self.remember_selection()
        self.update_buttons()
        if self.agent() == "codex" and self.codex_model_missing:
            self.refresh_catalog()

    def custom_model(self):
        # Restore the previous choice until the user accepts the custom ID.
        saved = self.settings.get("selections", {}).get(self.agent(), {})
        previous = saved.get("model", "")
        self.changing_controls = True
        self.model_select.set_selected(self.model_values.index(previous) if previous in self.model_values else 0)
        self.changing_controls = False
        panel = Panel(self, tr('Custom model'))
        content = box(spacing=12)
        entry = Gtk.Entry(placeholder_text=tr('Model ID'), text=previous)
        content.append(self.control(tr('Model ID'), entry))
        save = Gtk.Button(label=tr('Use model'))
        save.add_css_class("suggested-action")
        def apply(*_):
            model = entry.get_text().strip()
            if not model:
                return
            self.settings.setdefault("selections", {})[self.agent()] = {"model": model, "effort": ""}
            panel.destroy()
            self.render_models()
            self.save_settings()
        save.connect("clicked", apply)
        entry.connect("activate", apply)
        content.append(save)
        panel.set_content(content)
        panel.present()
        entry.grab_focus()

    def set_efforts(self, values, desired):
        self.effort_values = list(dict.fromkeys(v for v in values if v is not None))
        self.effort_select.set_model(Gtk.StringList.new([EFFORT_LABELS.get(v, v) for v in self.effort_values]))
        self.effort_select.set_selected(self.effort_values.index(desired) if desired in self.effort_values else 0)

    def update_model_hint(self):
        agent = self.agent()
        if not self.executables[agent]:
            text = tr('Agent not installed')
        elif agent in self.catalog_pending:
            text = tr('Loading models…')
        elif agent in self.catalog_errors:
            text = tr('Could not refresh models. Retry or use a custom model.')
        elif self.agent_models():
            text = tr('Refresh models from your installed agent')
        else:
            text = tr('Use the agent default or choose a model in its terminal.')
        self.model_hint.set_text(text)
        self.model_hint.set_tooltip_text(text)

    def refresh_catalog(self, force=False):
        agent = self.agent()
        if agent not in DISCOVERY_AGENTS or not self.executables[agent] or agent in self.catalog_pending:
            return
        if not force:
            if agent in self.catalog_attempted:
                return
            if agent == "codex":
                if not self.codex_model_missing:
                    return
            elif time.time() - self.catalogs.get(agent, {}).get("updated", 0) < 21600:
                return
        self.catalog_pending.add(agent)
        self.catalog_attempted.add(agent)
        self.update_model_hint()
        self.update_buttons()
        previous = self.models
        def loaded(models):
            # A connected app-server may have supplied newer capabilities
            # while the background CLI was still starting up.
            if agent == "codex" and self.models is not previous:
                self.catalog_pending.discard(agent)
                self.update_model_hint()
                self.update_buttons()
                return
            self.catalog_loaded(agent, models)
        self.worker(lambda: discover_models(agent, self.executables[agent]), loaded, lambda _: loaded(None))

    def catalog_loaded(self, agent, models):
        self.catalog_pending.discard(agent)
        if models:
            self.catalog_errors.discard(agent)
            if agent == "codex":
                # Codex maintains its own account-specific cache.
                self.update_models(models)
                return
            self.catalogs[agent] = {"models": models, "updated": time.time()}
            private_write(self.catalog_file, self.catalogs)
        else:
            self.catalog_errors.add(agent)
        if self.agent() == agent:
            self.remember_selection()
            self.render_models()
            self.update_buttons()

    def worker(self, operation, done=None, failed=None):
        def work():
            try:
                result = operation()
                if done:
                    ui(done, result)
            except Exception as error:
                ui(failed or self.failure, str(error))
        threading.Thread(target=work, daemon=True).start()

    def connected_models(self, models):
        if self.agent() == "codex":
            self.catalog_errors.discard("codex")
            self.update_models(models)
        elif self.agent() == "claude":
            self.catalog_loaded("claude", models)

    def permission_mode(self):
        if self.agent() == 'claude':
            mode = self.settings.get('claude_permissions', 'auto')
            return mode if mode in CLAUDE_PERMISSION_MODES else 'default'
        return self.settings.get('permissions', 'auto')

    def overlays(self):
        """Panels drawn over the content; a settings tab does not cover anything."""
        return [panel for panel in self.panels if isinstance(panel, Panel)]

    def sync_available(self):
        return (not self.busy and not self.terminal_pid and not self.delivery_pending
                and not self.image_pastes and not self.overlays())

    def update_buttons(self):
        available = not self.busy and not self.terminal_pid and not self.delivery_pending and not self.image_pastes
        installed = bool(self.executables[self.agent()])
        running = self.busy or bool(self.terminal_pid)
        self.send_button.set_label(tr('Queue') if running or self.delivery_pending else tr('Send'))
        self.send_button.set_sensitive(installed and not self.image_pastes)
        self.send_button.set_tooltip_text(tr('Enter: queue. Ctrl+Enter: send now. Shift+Enter: new line.')
                                         if running else tr('Enter: send. Shift+Enter: new line.'))
        self.terminal_button.set_sensitive(True)
        self.new_button.set_sensitive(available and not self.overlays())
        self.history_button.set_sensitive(not self.overlays())
        self.agent_select.set_sensitive(available)
        self.model_select.set_sensitive(available and bool(self.executables[self.agent()]) and self.agent() in MODEL_AGENTS)
        self.effort_select.set_sensitive(available and len(self.effort_values) > 1)
        self.effort_select.set_tooltip_text(tr('Effort') if len(self.effort_values) > 1 else tr('Effort is managed by this agent.'))
        self.refresh_models_button.set_sensitive(available and bool(self.executables[self.agent()]) and self.agent() in DISCOVERY_AGENTS and self.agent() not in self.catalog_pending)
        self.input_area.set_sensitive(True)
        # A queued message keeps the choice made when it was queued, so the box
        # stays available while working. External CLIs only receive the first
        # request's choice, so it would not apply to their follow-ups.
        self.publish.set_sensitive(not self.terminal_pid)
        self.publish.set_tooltip_text(tr('Applies to the messages you queue now. The current task keeps its choice.')
                                      if self.busy else None)
        self.stop_button.set_sensitive(running and not self.stopping)
        self.stop_button.set_visible(running)
        working = self.busy and not self.attention_waiting
        self.spinner.set_spinning(working)
        self.update_queue()
        self.update_choices()
        self.features_page.sync_sensitivity()

    def can_answer(self):
        """A reply can go now: into the running turn, or as a new one."""
        return (self.agent() in NATIVE_AGENTS and bool(self.executables[self.agent()])
                and not self.terminal_pid and not self.delivery_pending and not self.stopping
                and (not self.busy or bool(self.turn_id)))

    def choices_available(self):
        return self.can_answer() and not self.question_windows

    def update_choices(self):
        if self.reply_body:
            self.reply_body.set_choices_enabled(self.choices_available())

    def reply_to_choice(self, body, entry, question, choice):
        if body is not self.reply_body or body.choices_answered or not self.choices_available():
            return
        body.choices_answered = True
        entry['choices_answered'] = True
        body.set_choices_enabled(False)
        text = question + '\n' + choice
        # The answer keeps the publication choice of the turn that asked, even
        # when it opens a new turn after the Push changes switch has changed.
        publish = bool(entry.get('publish'))
        accepted = self.steer(text, publish=publish) if self.busy else self.submit(text, publish=publish)
        if not accepted:
            body.choices_answered = False
            entry.pop('choices_answered', None)
        self.save_conversation()
        self.update_choices()

    def follow_cursor(self):
        if self.cursor_scroll_id is None:
            def scroll():
                self.cursor_scroll_id = None
                self.input.scroll_mark_onscreen(self.input.get_buffer().get_insert())
                return False
            self.cursor_scroll_id = GLib.idle_add(scroll)

    def paste_image(self, view, *, from_signal=True):
        clipboard = view.get_clipboard()
        formats = clipboard.get_formats()
        if not (formats.contain_gtype(Gdk.Texture) or any(
                mime.startswith('image/') for mime in formats.get_mime_types())):
            return False  # Let TextView paste ordinary text at the cursor.
        if from_signal:
            view.stop_emission_by_name('paste-clipboard')
        if self.agent() not in NATIVE_AGENTS or self.terminal_pid:
            self.status.set_text(tr('Paste images directly into the external agent terminal.'))
            return True
        if len(self.draft_images) + self.image_pastes >= MAX_IMAGES:
            self.status.set_text(tr('Attach up to 4 images per message.'))
            return True
        self.image_pastes += 1
        self.update_buttons()
        def received(source, result):
            try:
                texture = source.read_texture_finish(result)
                if texture is None:
                    raise ValueError(tr('Could not read the clipboard image.'))
                data = texture.save_to_png_bytes().get_data()
                path = save_image(self.locations['state'] / 'attachments', data)
                self.draft_images.append(path)
                self.update_images()
            except (GLib.Error, OSError, ValueError) as error:
                self.status.set_text(str(error))
            finally:
                self.image_pastes -= 1
                self.update_buttons()
        clipboard.read_texture_async(None, received)
        return True

    def update_images(self):
        while self.image_strip.get_first_child():
            self.image_strip.remove(self.image_strip.get_first_child())
        for index, path in enumerate(self.draft_images, 1):
            tile = box(False, 0)
            try:
                texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(image_bytes(path)))
                picture = Gtk.Image.new_from_paintable(texture)
                picture.set_pixel_size(40)
                tile.append(picture)
            except (GLib.Error, OSError, ValueError):
                tile.append(Gtk.Image.new_from_icon_name('image-missing-symbolic'))
            title = tr('Remove image {number}', number=index)
            tile.append(self.queue_action('window-close-symbolic', title,
                        lambda _, p=path: self.remove_image(p)))
            self.image_strip.append(tile)
        self.image_strip.set_visible(bool(self.draft_images))

    def remove_image(self, path):
        self.draft_images.remove(path)
        self.update_images()

    def composer_key(self, _controller, key, _code, state):
        if ((key in (Gdk.KEY_v, Gdk.KEY_V) and state & Gdk.ModifierType.CONTROL_MASK) or
                (key == Gdk.KEY_Insert and state & Gdk.ModifierType.SHIFT_MASK)):
            return self.paste_image(self.input, from_signal=False)
        if key not in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            return False
        if state & Gdk.ModifierType.SHIFT_MASK:
            return False
        self.send(immediate=bool(state & Gdk.ModifierType.CONTROL_MASK))
        return True

    def queue_message(self, text, *, first=False, images=(), publish=None):
        if not self.settings.get("repository"):
            self.setup()
            return None
        self.ensure_history_id(text)
        publish = self.publish.get_active() if publish is None else publish
        entry = self.outbox.add(self.agent(), self.settings["repository"], self.settings.get("branch", ""),
                                self.thread_id, text, publish, first=first, images=images, conversation_id=self.history_id)
        self.save_conversation()
        self.save_settings()
        self.update_buttons()
        return entry

    def update_queue(self):
        entries = self.current_queue()
        self.queue_area.set_visible(bool(entries))
        native = self.agent() in NATIVE_AGENTS and not self.terminal_pid
        count = tr('{count} queued', count=len(entries))
        self.queue_count.set_text(f'{count} · {tr("Queue paused")}' if native and self.queue_paused else count)
        self.queue_count.set_tooltip_text(tr('Messages are saved until sent. Stop or an error pauses the queue.') if native else
                                         tr('Copy a message, paste it into the agent input, then use its send or queue keys. Remove it here after sending.'))
        resume = self.queue_paused or not self.busy
        title = tr('Resume queue') if resume else tr('Pause queue')
        self.queue_toggle.set_icon_name('media-playback-start-symbolic' if resume else 'media-playback-pause-symbolic')
        self.queue_toggle.set_tooltip_text(title)
        self.queue_toggle.update_property([Gtk.AccessibleProperty.LABEL], [title])
        self.queue_toggle.set_visible(native)
        self.queue_toggle.set_sensitive(not self.delivery_pending and not self.stopping)
        while self.queue_list.get_first_child():
            self.queue_list.remove(self.queue_list.get_first_child())
        for entry in entries:
            row = box(False, 2)
            row.add_css_class('queue-row')
            if native:
                row.append(self.queue_publish(entry))
            preview = Gtk.Label(label=' '.join(message_text(entry['text'], entry.get('images', [])).split()), xalign=0, hexpand=True,
                                ellipsize=Pango.EllipsizeMode.END, width_chars=1, max_width_chars=1)
            details = [message_text(entry['text'], entry.get('images', []))]
            if not native:
                details.append(tr('Push changes') if entry['publish'] else tr('Local changes only'))
            warning = None
            if not self.queue_matches(entry):
                warning = tr('From another conversation or repository. Edit to reuse.')
            if entry.get('state') == 'uncertain':
                warning = tr('Delivery unconfirmed. Check the conversation before editing and retrying.')
            if warning:
                details.append(warning)
                indicator = Gtk.Image.new_from_icon_name('dialog-warning-symbolic')
                indicator.set_tooltip_text(warning)
                indicator.update_property([Gtk.AccessibleProperty.LABEL], [warning])
                row.append(indicator)
            preview.set_tooltip_text('\n\n'.join(details))
            row.append(preview)
            if native:
                title = tr('Direct now') if self.busy else tr('Send now')
                now = self.queue_action(DIRECTION_ICON, title,
                                        lambda _, e=entry: self.send_queued_now(e))
                if self.busy and self.agent() == 'claude':
                    now.set_tooltip_text(title + '\n' + tr('Interrupt and continue in the same conversation.'))
                now.set_sensitive(not self.delivery_pending and not self.stopping and self.queue_matches(entry)
                                  and entry.get('state') == 'pending' and entry is not self.redirect_entry
                                  and (not self.busy or bool(self.turn_id)))
            else:
                now = self.queue_action('edit-copy-symbolic', tr('Copy to terminal'),
                                        lambda _, e=entry: self.copy_to_terminal(e['text']))
            row.append(now)
            for icon, title, action in (('document-edit-symbolic', tr('Edit'), self.edit_queued),
                                        ('user-trash-symbolic', tr('Remove'), self.remove_queued)):
                button = self.queue_action(icon, title, lambda _, e=entry, fn=action: fn(e))
                button.set_sensitive(entry.get('state') != 'sending' and entry is not self.redirect_entry)
                row.append(button)
            self.queue_list.append(row)

    def queue_publish(self, entry):
        """The queued message's own Push changes choice, changeable until it is sent."""
        check = Gtk.CheckButton(active=entry['publish'], valign=Gtk.Align.CENTER)
        check.set_margin_end(4)  # With the row's spacing, the composer box's gap to its label.
        check.add_css_class('queue-publish')
        title = tr('Push changes')
        check.set_tooltip_text(title + '\n' + tr('Applies when this message is sent.'))
        check.update_property([Gtk.AccessibleProperty.LABEL], [title])
        check.set_sensitive(entry.get('state') == 'pending' and entry is not self.redirect_entry)
        check.connect('toggled', lambda button: self.set_queued_publish(entry, button.get_active()))
        return check

    def set_queued_publish(self, entry, publish):
        if entry not in self.outbox.entries or entry.get('state') != 'pending' or entry is self.redirect_entry:
            return
        entry['publish'] = publish
        self.outbox.save()

    @staticmethod
    def queue_action(icon, title, action):
        image = Gtk.Image.new_from_gicon(icon) if isinstance(icon, Gio.Icon) else Gtk.Image.new_from_icon_name(icon)
        button = Gtk.Button(child=image, tooltip_text=title)
        button.add_css_class('flat')
        button.add_css_class('queue-action')
        button.update_property([Gtk.AccessibleProperty.LABEL], [title])
        button.connect('clicked', action)
        return button

    def toggle_queue(self):
        self.queue_paused = not self.queue_paused if self.busy else False
        self.drain_queue()
        self.update_buttons()

    def edit_queued(self, entry):
        if entry not in self.outbox.entries or entry.get('state') == 'sending' or entry is self.redirect_entry:
            return
        buffer = self.input.get_buffer()
        if buffer.get_char_count() or self.draft_images or self.image_pastes:
            self.status.set_text(tr('Keep or clear your draft before editing a queued message.'))
            self.input.grab_focus()
            return
        self.queue_paused = True
        self.publish.set_active(entry['publish'])
        buffer.set_text(entry['text'])
        self.draft_images = list(entry.get('images', []))
        self.update_images()
        self.outbox.remove(entry)
        self.save_conversation()
        self.update_buttons()
        self.input.grab_focus()

    def remove_queued(self, entry):
        if entry not in self.outbox.entries or entry.get('state') == 'sending' or entry is self.redirect_entry:
            return
        self.outbox.remove(entry)
        self.update_buttons()

    def copy_to_terminal(self, text):
        self.get_clipboard().set(text)
        if self.terminal_pid and self.vte:
            self.vte.grab_focus()
        self.status.set_text(tr('Copied. Paste into the agent input with Ctrl+Shift+V.'))

    def send_queued_now(self, entry):
        if (entry not in self.outbox.entries or entry is self.redirect_entry or self.delivery_pending or self.stopping
                or entry.get('state') != 'pending' or not self.queue_matches(entry)):
            return
        if self.busy:
            self.steer(entry['text'], queued_entry=entry, images=entry.get('images', []))
        else:
            self.submit(entry['text'], queued_entry=entry, publish=entry['publish'], images=entry.get('images', []))

    def current_queue(self):
        return [entry for entry in self.outbox.for_agent(self.agent())
                if not entry.get('conversation_id') or entry['conversation_id'] == self.history_id]

    def queue_matches(self, entry):
        return (not entry.get('conversation_id') or entry['conversation_id'] == self.history_id) and self.outbox.matches(entry, self.settings.get('repository'), self.settings.get('branch', ''), self.thread_id)

    def drain_queue(self):
        if self.busy or self.delivery_pending or self.terminal_pid or self.stopping:
            return False
        if self.redirect_entry:
            entry, self.redirect_entry = self.redirect_entry, None
        elif not self.queue_paused and self.agent() in NATIVE_AGENTS and not self.question_windows:
            # A question still open was asked before the queue's next message: answer it first.
            entries = self.current_queue()
            entry = entries[0] if entries else None
        else:
            return False
        if entry:
            if entry.get('state') != 'pending' or not self.queue_matches(entry):
                self.queue_paused = True
                self.update_buttons()
                return False
            if not self.submit(entry['text'], queued_entry=entry, publish=entry['publish'], images=entry.get('images', [])):
                self.queue_paused = True
                self.update_buttons()
        return False

    def add_message(self, role, text, identifier=None, save=True, *, complete=True, choices_answered=False, images=(),
                    agent=None, publish=None):
        if self.reply_body:
            self.reply_body.set_choices_enabled(False)
        self.reply_body = None
        # The agent the message was exchanged with, so that another agent can
        # later tell what it has not seen.
        entry = {"role": role, "text": text, "agent": agent or self.agent()}
        if role == SWITCH_ROLE:
            marker = label(tr('Continuing with {agent}', agent=AGENTS.get(entry['agent'], text)).upper(), "agent-switch")
            marker.set_selectable(False)
            self.transcript.append(marker)
            self.messages.append(entry)
            if save:
                self.save_conversation()
            self.scroll.to_end()
            return None
        if images:
            entry['images'] = list(images)
        if choices_answered:
            entry['choices_answered'] = True
        card = box(spacing=6)
        card.add_css_class("message")
        if role == tr('You'):
            card.add_css_class("user-message")
        card.append(label(role, "card-role"))
        is_agent = role in {tr('Agent'), 'Agent', 'Agente'} and self.agent() in NATIVE_AGENTS
        body = MessageBody(message_text(text, images), complete=complete, choices_answered=choices_answered,
                           on_choice=(lambda q, a: self.reply_to_choice(body, entry, q, a)) if is_agent else None)
        if is_agent:
            # A choice answered later may push only if every message in this
            # turn so far allowed it.
            entry['publish'] = bool(self.turn_consent if publish is None else publish)
            self.reply_body = body
            self.update_choices()
        card.append(body)
        self.transcript.append(card)
        if self.agent() in NATIVE_AGENTS or role == tr("Error"):
            self.content.set_visible_child_name("chat")
        if identifier:
            self.cards[identifier] = body
        self.messages.append(entry)
        if identifier:
            self.message_entries[identifier] = entry
        if save:
            self.save_conversation()
        self.scroll.to_end(force=role == tr('You'))
        return body

    def ensure_history_id(self, text=''):
        if self.history_id is None:
            agent = self.selected_agent or self.agent()
            self.history_id = self.history.new_id(conversation_name(text), agent)
            self.history_ids[agent] = self.history_id
            self.settings['history_ids'] = self.history_ids
            private_write(self.settings_file, self.settings)
        return self.history_id

    def restore_draft(self, draft):
        self.input.get_buffer().set_text(draft.get('text', ''))
        self.draft_images = list(draft.get('images', []))
        self.publish.set_active(draft.get('publish', self.settings.get('publish', True)))
        self.update_images()

    def save_conversation(self):
        private_write(self.session_file, self.messages[-150:])
        buffer = self.input.get_buffer()
        draft = {'text': buffer.get_text(*buffer.get_bounds(), False),
                 'images': list(self.draft_images), 'publish': self.publish.get_active()}
        if not (self.messages or draft['text'] or draft['images'] or self.history_id):
            return
        agent = self.selected_agent or self.agent()
        if self.thread_id and agent in NATIVE_AGENTS:
            self.sessions[agent] = self.thread_id
        text = next((m['text'] for m in self.messages if m['role'] in USER_ROLES), draft['text'])
        named = self.settings.get('conversation_names', {}).get(agent, {})
        name = named.get('name') if named.get('thread_id') == self.thread_id else None
        identifier = self.ensure_history_id(text)
        self.history.save(identifier, {
            'name': name or conversation_name(text), 'agent': agent, 'thread_id': self.thread_id,
            'repository': self.settings.get('repository', ''), 'branch': self.settings.get('branch', ''),
            'draft': draft, 'replay_context': self.replay_context, 'sessions': dict(self.sessions),
            'selection': self.settings.get('selections', {}).get(agent, {}),
        }, self.messages)

    def remember_conversation_name(self, agent, thread_id, name, named):
        if self.agent() != agent or self.thread_id != thread_id:
            return
        self.settings.setdefault('conversation_names', {})[agent] = {
            'thread_id': thread_id, 'name': name,
        }
        self.save_settings()
        if not named:
            self.add_message(tr('Agent'), tr('Could not set the conversation name in the agent history. Your request will continue.'))

    def scroll_down(self):
        self.scroll.to_end()

    def update_latest_button(self, adjustment):
        self.latest_button.set_visible(
            adjustment.get_value() < adjustment.get_upper() - adjustment.get_page_size() - 2)

    def failure(self, message):
        had_task = self.busy or self.delivery_pending or self.active_task is not None
        self.queue_paused = True
        self.redirect_entry = None
        self.stopping = False
        self.delivery_pending = False
        for entry in self.current_queue():
            if entry.get('state') == 'sending':
                self.outbox.mark(entry, 'uncertain')
        self.finish_activity("failed")
        self.busy = False
        self.turn_id = None
        self.status.set_text(tr('Needs attention'))
        self.add_message(tr('Error'), message)
        self.update_buttons()
        if had_task:
            self.note_finished("failed")
        GLib.idle_add(self.quit_if_idle)

    def send(self, *_, queued=False, immediate=False):
        buffer = self.input.get_buffer()
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False).strip()
        images = list(self.draft_images)
        if self.image_pastes:
            return
        if images and (self.agent() not in NATIVE_AGENTS or self.terminal_pid):
            self.status.set_text(tr('Use Codex or Claude to send these images, or remove them.'))
            return
        if text or images:
            running = self.busy or self.terminal_pid or self.delivery_pending
            if queued or (running and not immediate):
                accepted = self.queue_message(text, images=images) is not None
            elif self.terminal_pid:
                accepted = self.queue_message(text, images=images) is not None
                if accepted:
                    self.copy_to_terminal(text)
            elif self.busy:
                accepted = self.steer(text, **({"images": images} if images else {}))
            elif self.delivery_pending:
                accepted = False
            else:
                accepted = self.submit(text, **({"images": images} if images else {}))
            if accepted:
                buffer.set_text("")
                self.draft_images = []
                self.update_images()
                self.save_conversation()

    def steer(self, text, *, queued_entry=None, images=(), publish=None):
        if self.delivery_pending or self.stopping or not self.turn_id or self.agent() not in NATIVE_AGENTS:
            return False
        entry = queued_entry or self.queue_message(text, first=True, images=images, publish=publish)
        if not entry:
            return False
        self.delivery_pending = True
        client, thread_id, turn_id, epoch = self.client, self.thread_id, self.turn_id, self.client_epoch
        is_claude = self.agent() == 'claude'
        if is_claude:
            # The bidirectional Claude protocol offers interrupt, not turn/steer.
            # Wait for BOTH interrupt acknowledgement and the terminal result.
            self.redirect_entry = entry
            self.status.set_text(tr('Interrupting to redirect…'))
        else:
            self.outbox.mark(entry, 'sending')
        self.update_buttons()
        def accepted(result):
            if epoch != self.client_epoch:
                return
            self.delivery_pending = False
            if not is_claude:
                if entry in self.outbox.entries:
                    self.outbox.remove(entry)
                self.add_message(tr('You'), text, images=images)
            self.update_buttons()
            self.drain_queue()
            self.quit_if_idle()
        def rejected(message):
            if epoch != self.client_epoch:
                return
            self.delivery_pending = False
            self.redirect_entry = None
            self.queue_paused = True
            if not is_claude:
                self.outbox.mark(entry, 'uncertain')
            self.status.set_text(tr('Message kept in queue. Check delivery before retrying.'))
            self.add_message(tr('Error'), message)
            self.update_buttons()
            self.quit_if_idle()
        # Claude starts a new turn with the message's own choice. Codex adds the
        # message to the running turn, so say when its choice differs. Either
        # way, a local-only message withdraws the turn's consent for answers.
        if not entry['publish']:
            self.turn_consent = False
        steered = text
        if not is_claude and self.turn_publish is not None and entry['publish'] != self.turn_publish:
            steered = (text + '\n\n' if text else '') + publication_note(entry['publish'])
        self.worker(lambda: client.request('turn/interrupt', {'threadId': thread_id, 'turnId': turn_id})
                    if is_claude else client.steer(thread_id, turn_id, steered, **({"images": images} if images else {})), accepted, rejected)
        return True

    def sync(self):
        """Refresh the customization list from the repository; applies nothing."""
        if not self.settings.get("repository"):
            self.setup()
            return
        self.features_page.refresh(fetch=True)
        self.show_page("features")

    def tab_for(self, name):
        return {"chat": self.chat_tab, "features": self.features_tab, "settings": self.settings_tab}[name]

    def show_page(self, name):
        if name != "settings" and self.setup_panel in self.panels:
            self.setup_panel.destroy(back=False)
        self.pages.set_visible_child_name(name)
        self.tab_for(name).set_active(True)
        if name == "features":
            self.features_page.refresh()
        elif not self.panels:
            self.input.grab_focus()

    def features_applied(self, snapshot, outcomes, problem=None, removed=None):
        """Report a plugin-side apply and hand anything left to the agent."""
        self.busy = False
        if "machine" not in self.settings:
            self.settings["machine"] = snapshot.machine_name
            self.save_settings()
        self.update_buttons()
        entries = (removed or {}).get("entries", [])
        published = (removed or {}).get("problem")
        removing = {feature.id for feature, _ in entries}
        rest = [outcome for outcome in outcomes if outcome.feature.id not in removing]
        local = any(outcome.delegated or outcome.errors for outcome in rest)
        cleanup = [(feature, done) for feature, done in entries if needs_agent(feature, done, outcomes, published)]
        if local or cleanup:
            tasks = []
            if cleanup:
                ids = {feature.id for feature, _ in cleanup}
                tasks.append(removal(cleanup, [o for o in outcomes if o.feature.id in ids], results_path(self),
                                     machine=snapshot.machine_name, local_catalog=local_catalog(self),
                                     problem=published))
            if local:
                tasks.append(delegation(rest, results_path(self), machine=snapshot.machine_name,
                                        catalog_errors=snapshot.errors))
            if local or any(o.delegated or o.errors for o in outcomes):
                self.show_page("chat")  # Work on this machine: follow it in the conversation.
            if cleanup and len(entries) == 1:
                title = tr('Remove “{title}” from the repository', title=entries[0][0].title)
            elif cleanup:
                title = tr('Remove {count} customizations from the repository', count=len(entries))
            else:
                title = tr('Finish applying customizations')
            started = self.submit(title, features_task="\n\n".join(tasks), publish=True if cleanup else None)
            if started and cleanup and self.pages.get_visible_child_name() == "features":
                self.status.set_text(tr('Removed here. The agent is tidying the repository’s documentation…'))
        else:
            message = tr('Customizations applied.')
            if len(entries) == 1:
                message = tr('“{title}” was removed from the repository.', title=entries[0][0].title)
            elif entries:
                message = tr('{count} customizations were removed from the repository.', count=len(entries))
            if problem:
                message += " " + tr('Not published: {problem}', problem=problem.splitlines()[0][:160])
            self.status.set_text(message)
        self.features_page.refresh()

    def adjust_after_release(self, snapshot, feature, impact):
        self.show_page("chat")
        self.submit(tr('Adjust “{title}” after the Omarchy update', title=feature.title),
                    features_task=release_request(feature, impact, snapshot.release["from"], snapshot.release["to"]))

    def migrate_catalog(self):
        self.show_page("chat")
        self.submit(tr('Create the customizations catalog'), migrate=True)

    def ask_agent_about_catalog(self, errors):
        self.show_page("chat")
        self.submit(tr('Fix the customizations catalog'), features_task=(
            "CORRIGIR O CATÁLOGO DE CONFIGURAÇÕES. O plugin encontrou estes problemas em features.toml; "
            "corrija o repositório seguindo a seção 'Catálogo de configurações' do procedimento e valide:\n"
            + "\n".join(f"- {error}" for error in errors)))

    def discuss_feature(self, feature):
        self.show_page("chat")
        buffer = self.input.get_buffer()
        prefix = tr('About the customization “{title}” ({id}): ', title=feature.title, id=feature.id)
        if not buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False).strip():
            buffer.set_text(prefix)
        self.input.grab_focus()

    def submit(self, text, sync=False, create=False, *, queued_entry=None, publish=None, review_existing=False, images=(),
               features_task=None, migrate=False):
        if self.busy or self.terminal_pid or self.delivery_pending:
            self.status.set_text(tr('Stop the current task first.'))
            return False
        if not self.settings.get("repository"):
            self.setup()
            return False
        if self.agent() == "codex" and not shutil.which("codex"):
            self.failure(tr('Install Codex or choose another agent.'))
            return False
        if images and self.agent() not in NATIVE_AGENTS:
            self.status.set_text(tr('Use Codex or Claude to send these images, or remove them.'))
            return False
        try:
            for path in images:
                image_bytes(path)
        except (OSError, ValueError):
            self.status.set_text(tr('The image attachment is missing or invalid.'))
            return False
        self.save_settings()
        publish = (self.publish.get_active() if publish is None else publish) or create
        native = self.agent() in NATIVE_AGENTS
        workflow = workflow_text()
        digest = workflow_digest(workflow)
        # A new Claude session reads the procedure in its system prompt.
        in_system = self.agent() == "claude" and not self.thread_id
        known = self.prompt_sessions.get(self.thread_id) if native and self.thread_id else None
        try:
            prompt = make_prompt(
                text, repository=self.settings["repository"], branch=self.settings.get("branch", ""),
                sync=sync, publish=publish, create=create,
                review_existing=review_existing,
                thread_id=self.thread_id if self.agent() in NATIVE_AGENTS else None,
                locations=self.locations, features_task=features_task, migrate=migrate,
                machine=machine_name(self.settings),
                checkout=checkout.location(self.locations["workspace"], self.settings["repository"]),
                local_catalog=local_catalog(self),
                workflow_sent=in_system or (native and bool(self.thread_id)
                                            and self.workflow_sessions.get(self.thread_id) == digest),
                context_sent=known,
            )
        except ValueError as error:
            self.failure(str(error))
            return False
        # Remembered once the session has received it, when the turn starts.
        self.workflow_pending = digest if native and (in_system or workflow in prompt) else None
        self.prompt_pending = prompt.sent if native else None
        if self.replay_context:
            prompt = transcript_context(self.replay_context, resumed=bool(self.thread_id)) + prompt
        self.last_prompt = prompt
        self.features_pending = bool(features_task or migrate or sync)
        self.stopping = False
        self.active_task = begin_task(
            self.locations, self.settings["repository"], self.settings.get("branch", ""),
            "create" if create else "sync" if sync else "change", self.agent(), private_write,
        )
        if self.agent() not in NATIVE_AGENTS:
            return self.launch_external(prompt)
        # An agent that joins a conversation names its new session after it.
        title = self.conversation_title()
        model, effort = self.selection()
        if self.agent() == "claude" and self.client and (
                self.client.model, self.client.effort, self.client.permission_mode
        ) != (model, effort, self.permission_mode()):
            self.close_client()
        self.add_message(tr('You'), text, images=images)
        self.busy = True
        self.turn_publish = publish
        self.turn_consent = bool(publish)
        self.delivery_pending = True
        if queued_entry:
            self.outbox.mark(queued_entry, 'sending')
        self.status.set_text(tr('Working…') if self.ready else tr('Connecting…'))
        self.status.set_tooltip_text(None)
        self.codex_meter.start()
        self.update_buttons()
        model, effort = self.selection()
        if not self.client:
            epoch = self.client_epoch
            def receive(message):
                def deliver():
                    if epoch == self.client_epoch:
                        self.event(message)
                ui(deliver)
            if self.agent() == "claude":
                self.client = ClaudeClient(receive, executable=self.executables["claude"],
                                           model=model, effort=effort, session_id=self.thread_id,
                                           permission_mode=self.permission_mode(),
                                           system_prompt_file=ROOT / "plugin/WORKFLOW.md")
            else:
                self.client = CodexClient(receive)
                self.codex_meter.restart()
        client = self.client
        agent, repository, branch = self.agent(), self.settings['repository'], self.settings.get('branch', '')
        name = title or conversation_name(text, sync=sync, create=create, review_existing=review_existing)
        def execute():
            # A quick reopen may overlap shutdown of the previous CLI. Wait in
            # the worker, never in the UI, before resuming the same conversation.
            for closing in self.closing_clients:
                closing.join()
            self.closing_clients.clear()
            if not self.ready:
                try:
                    self.client.start()
                    models = self.client.models()
                except Exception:
                    self.close_client()
                    raise
                self.ready = True
                ui(self.connected_models, models)
            if not self.thread_loaded:
                result = self.client.start_thread(model, self.permission_mode(), self.thread_id)
                previous_thread = self.thread_id
                self.thread_id = result["thread"]["id"]
                self.thread_loaded = True
                ui(self.outbox.bind_thread, agent, repository, branch, previous_thread, self.thread_id, self.history_id)
                ui(self.save_settings)
                if not previous_thread:
                    # Name only new sessions, once. Resuming must preserve a
                    # name edited by the user in the agent's own history.
                    named = True
                    try:
                        client.set_thread_name(self.thread_id, name)
                    except (RpcError, OSError):
                        named = False  # Older CLIs may not support renaming.
                    ui(self.remember_conversation_name, agent, self.thread_id, name, named)
            return self.client.turn(self.thread_id, prompt, model, effort, **({"images": list(images)} if images else {}))
        self.worker(execute, lambda r: self.started(r["turn"]["id"], queued_entry) if client is self.client else None)
        return True

    @staticmethod
    def remember_session(store, location, session, value):
        store.pop(session, None)
        store[session] = value
        while len(store) > 200:
            store.pop(next(iter(store)))
        private_write(location, store)

    def remember_workflow(self, session, digest):
        self.remember_session(self.workflow_sessions, self.workflow_file, session, digest)

    def forget_delivered(self):
        """After the agent summarizes its conversation, the next request carries the context again.

        Claude rebuilds its system prompt, procedure included, when it summarizes;
        Codex may have summarized away the message that carried it."""
        session = self.thread_id
        self.prompt_pending = None  # Nothing from the current request counts as known either.
        if self.agent() != "claude":
            self.workflow_pending = None
        if not session:
            return
        if self.prompt_sessions.pop(session, None) is not None:
            private_write(self.prompt_file, self.prompt_sessions)
        if self.agent() != "claude" and self.workflow_sessions.pop(session, None) is not None:
            private_write(self.workflow_file, self.workflow_sessions)

    def finish_activity(self, status, spent=None):
        self.clear_questions()
        finish_task(self.active_task, status, private_write, spent)
        self.active_task = None

    def started(self, turn_id, queued_entry=None):
        if self.workflow_pending and self.thread_id:
            self.remember_workflow(self.thread_id, self.workflow_pending)
        self.workflow_pending = None
        if self.prompt_pending and self.thread_id:
            self.remember_session(self.prompt_sessions, self.prompt_file, self.thread_id, self.prompt_pending)
        self.prompt_pending = None
        self.replay_context = []
        self.save_conversation()
        self.delivery_pending = False
        if self.busy:
            self.turn_id = turn_id
        if queued_entry and queued_entry in self.outbox.entries:
            self.outbox.remove(queued_entry)
        self.update_buttons()
        # A fast response may finish before the request acknowledgement arrives.
        if not self.busy:
            self.drain_queue()
            self.quit_if_idle()

    def event(self, message):
        method = message.get("method", "")
        params = message.get("params", {})
        if "id" in message:
            self.request_from_agent(message)
            return
        if params.get("threadId") and self.thread_id and params["threadId"] != self.thread_id:
            return
        if method == "session/started":
            self.thread_id = params["id"]
            self.save_settings()
        elif method in {"question/cancelled", "serverRequest/resolved"}:
            identifier = params.get("requestId") if method == "serverRequest/resolved" else params.get("id")
            panel = self.question_windows.pop(identifier, None)
            if panel:
                panel.destroy()
            self.update_attention(force=True)
            self.update_buttons()
        elif method == "turn/started":
            self.turn_id = params["turn"]["id"]
            self.update_buttons()
        elif method == "item/agentMessage/delta":
            identifier = params["itemId"]
            if identifier not in self.cards:
                self.add_message(tr('Agent'), "", identifier, complete=False)
            current = self.cards[identifier].get_text()
            self.cards[identifier].set_text(current + params.get("delta", ""), complete=False)
            self.scroll_down()
        elif method == "item/started":
            item = params.get("item", {})
            if item.get("id"):
                self.tool_items[item["id"]] = item
            kind = item.get("type", "")
            if kind == "contextCompaction":
                self.forget_delivered()
            if kind == "commandExecution":
                self.status.set_text(tr('Running: ') + item.get("command", "")[:110])
            elif kind == "mcpToolCall":
                self.status.set_text(tr('Tool: ') + str(item.get("tool", item.get("server", "")))[:110])
        elif method == "item/completed":
            item = params.get("item", {})
            identifier = item.get("id")
            if item.get("type") == "contextCompaction":
                self.forget_delivered()
            elif item.get("type") == "agentMessage":
                text = item.get("text", "")
                if identifier in self.cards:
                    self.cards[identifier].set_text(text, complete=True)
                    # Store complete messages, not every streaming fragment.
                    self.message_entries[identifier]["text"] = text
                    self.save_conversation()
                    self.scroll_down()
                else:
                    self.add_message(tr('Agent'), text, identifier)
                questions = async_questions(item)
                if questions and identifier:
                    self.ask_async(identifier, questions)
        elif method == "turn/completed":
            turn = params.get("turn", {})
            if turn.get('id') and self.turn_id and turn['id'] != self.turn_id:
                return
            self.busy = False
            self.turn_id = None
            if turn.get("error") or turn.get('status') == 'failed':
                self.failure(str((turn.get('error') or {}).get('message', tr('Task failed.'))))
            else:
                spent = turn.get("usage") or self.codex_meter.result()
                share, detail = usage.summary(spent)
                ended = tr('Stopped') if turn.get("status") == "interrupted" else tr('Done')
                self.status.set_text(ended + (" · " + share if share else ""))
                self.status.set_tooltip_text(detail)
                self.finish_activity("interrupted" if turn.get("status") == "interrupted" else "response_completed", spent)
                if self.question_windows:
                    self.status.set_text(tr('Waiting for your reply'))
                if turn.get('status') != 'completed' and not self.redirect_entry:
                    self.queue_paused = True
                self.stopping = False
            self.update_buttons()
            self.save_settings()
            if self.features_pending or self.pages.get_visible_child_name() == "features":
                self.features_pending = False
                self.features_page.refresh()
            self.drain_queue()
            if turn.get("status") == "completed":
                self.note_finished("done")
            GLib.idle_add(self.quit_if_idle)
        elif method == "client/disconnected":
            self.ready = False
            self.thread_loaded = False
            self.failure(tr('Agent disconnected. Send again to reconnect.'))
            self.close_client()
        elif method == "error":
            self.add_message(AGENTS[self.agent()], str(params.get("message", params.get("error", params))))
        elif method == "item/autoApprovalReview/started":
            self.codex_meter.review()
            self.status.set_text(tr('Reviewing approval…'))
        elif method == "thread/tokenUsage/updated":
            self.codex_meter.update(params.get("tokenUsage"))
        elif method == "thread/compacted":
            self.forget_delivered()

    def stop(self):
        self.queue_paused = True
        self.redirect_entry = None
        if self.terminal_pid:
            # A real keypress in the PTY preserves the agent's interrupt semantics.
            self.vte.feed_child(b"\x03")
            self.status.set_text(tr('Interrupt sent. Use /exit to close the CLI.'))
        elif self.turn_id:
            self.stopping = True
            client, thread_id, turn_id = self.client, self.thread_id, self.turn_id
            def failed(message):
                self.stopping = False
                self.add_message(tr('Error'), message)
                self.update_buttons()
            self.worker(lambda: client.request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}), failed=failed)
        self.update_buttons()

    def request_from_agent(self, message):
        identifier, method, params = message["id"], message["method"], message.get("params", {})
        dialog = Panel(self, tr('Your input'))
        content = box(spacing=12)
        for side in ("top", "bottom", "start", "end"):
            getattr(content, "set_margin_" + side)(20)
        dialog.set_content(content)
        answered = [False]
        def answer(result=None, error=None):
            if answered[0]:
                return
            answered[0] = True
            self.client.respond(identifier, result, error)
            self.question_windows.pop(identifier, None)
            dialog.destroy()
            self.update_attention(force=True)
            if not self.question_windows:
                self.status.set_text(tr('Working…') if self.busy else tr('Ready'))
            self.update_buttons()
        buttons = box(False, 8)
        content.append(label(params.get("reason") or params.get("message") or tr('Review this request.')))
        decline = {"decision": "decline"}
        if method in {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}:
            item = self.tool_items.get(params.get("itemId"), {})
            details = params.get("command") or item.get("changes") or params
            content.append(label(details if isinstance(details, str) else json.dumps(details, ensure_ascii=False, indent=2)))
            if params.get("cwd"):
                content.append(label(params["cwd"], "muted"))
            available = params.get("availableDecisions")
            approve = {"decision": "accept"} if available is None or "accept" in available else None
        elif method == "item/permissions/requestApproval":
            content.append(label(json.dumps(params.get("permissions", {}), ensure_ascii=False, indent=2)))
            approve = {"permissions": params.get("permissions", {}), "scope": "turn"}
            decline = {"permissions": {}, "scope": "turn"}
        elif method == "item/tool/requestUserInput":
            questions = params.get("questions", [])
            read, first_input, _ = question_fields(content, questions)
            def question_answer():
                answers = read()
                return None if answers is None else {
                    "answers": {q["id"]: {"answers": values} for q, values in zip(questions, answers)}}
            approve = question_answer
            decline = {"answers": {}}
        elif method == "mcpServer/elicitation/request":
            decline = {"action": "decline"}
            if params.get("mode") == "url":
                url = params.get("url", "")
                if url.startswith(("https://", "http://localhost", "http://127.0.0.1")):
                    browser = Gtk.LinkButton(uri=url, label=tr('Open in browser'))
                    browser.connect("activate-link", lambda button: self.open_link(button.get_uri()))
                    content.append(browser)
                approve = {"action": "accept"}
            elif params.get("mode") in ("form", "openai/form", "openaiForm"):
                schema = params.get("requestedSchema", {})
                content.append(label(tr('Requested fields')))
                content.append(label(json.dumps(schema, ensure_ascii=False, indent=2)))
                entry = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR)
                entry.set_size_request(-1, 100)
                entry.get_buffer().set_text("{}")
                content.append(entry)
                validation = label("")
                content.append(validation)
                def form_answer():
                    b = entry.get_buffer()
                    try:
                        value = json.loads(b.get_text(b.get_start_iter(), b.get_end_iter(), False))
                        if not isinstance(value, dict):
                            raise ValueError(tr('Enter a JSON object.'))
                        missing = [key for key in schema.get("required", []) if key not in value]
                        if missing:
                            raise ValueError(tr('Required: ') + ", ".join(missing))
                        return {"action": "accept", "content": value}
                    except ValueError as error:
                        validation.set_text(str(error))
                        return None
                approve = form_answer
            else:
                content.append(label(tr('Verification required. Continue in the terminal.')))
                approve = None
        else:
            content.append(label(tr('Continue this request in the terminal.')))
            approve = None
            decline = None
        cancel = Gtk.Button(label=tr('Decline') if "Approval" in method else tr('Cancel'))
        cancel.connect("clicked", lambda *_: answer(decline, None if decline is not None else {"code": -32601, "message": "Unsupported request"}))
        buttons.append(cancel)
        if approve is not None:
            accept = Gtk.Button(label=tr('Reply') if callable(approve) else tr('Allow once'))
            accept.add_css_class("suggested-action")
            def accept_clicked(*_):
                value = approve() if callable(approve) else approve
                if value is not None:
                    answer(value)
            accept.connect("clicked", accept_clicked)
            buttons.append(accept)
        content.append(buttons)
        dialog.on_close = lambda: answer(decline, None if decline is not None else {"code": -32601, "message": "Unsupported request"})
        self.question_windows[identifier] = dialog
        dialog.present()
        self.status.set_text(tr('Waiting for your reply'))
        self.update_attention(force=True)
        self.update_buttons()
        if method == "item/tool/requestUserInput" and first_input:
            first_input.grab_focus()

    def ask_async(self, identifier, questions):
        """Codex's request_user_input_async: the model asked without waiting.

        The answer goes back as the user's next message, into the running turn
        or as a new one. The question stays open when the turn that asked ends,
        until the user answers or closes it."""
        key = "async:" + identifier
        if key in self.question_windows:
            return
        # The answer may arrive after this turn ends and the Push changes
        # switch has changed for queued messages. It may push only if every
        # message in the asking turn allowed it: the question may be about any.
        publish = bool(self.turn_consent)
        dialog = Panel(self, tr('Your input'))
        dialog.lasting = True
        content = box(spacing=12)
        for side in ("top", "bottom", "start", "end"):
            getattr(content, "set_margin_" + side)(20)
        dialog.set_content(content)
        # Codex tells the model that its first option is preselected.
        read, first_input, problem = question_fields(content, [
            {"question": q["title"], "options": [{"label": option} for option in q["options"]]}
            for q in questions], preselect=True)
        def close():
            if self.question_windows.get(key) is not dialog:
                return
            self.question_windows.pop(key)
            dialog.destroy()
            self.update_attention(force=True)
            if not self.question_windows:
                self.status.set_text(tr('Working…') if self.busy else tr('Ready'))
            self.update_buttons()
            self.drain_queue()
        def reply(*_):
            answers = read()
            if answers is None:
                return
            text = async_answer(questions, [", ".join(values) for values in answers])
            accepted = self.can_answer() and (
                self.steer(text, publish=publish) if self.busy else self.submit(text, publish=publish))
            if accepted:
                close()
            else:
                problem.set_text(tr('The answer could not be sent now. Try again in a moment.'))
        buttons = box(False, 8)
        cancel = Gtk.Button(label=tr('Cancel'))
        cancel.connect("clicked", lambda *_: close())
        buttons.append(cancel)
        send = Gtk.Button(label=tr('Reply'))
        send.add_css_class("suggested-action")
        send.connect("clicked", reply)
        buttons.append(send)
        content.append(buttons)
        dialog.on_close = close
        self.question_windows[key] = dialog
        dialog.present()
        self.status.set_text(tr('Waiting for your reply'))
        self.update_attention(force=True)
        self.update_buttons()
        if first_input:
            first_input.grab_focus()

    def launch_external(self, prompt):
        agent = self.agent()
        if not self.executables[agent]:
            self.failure(tr("Install {agent} from the Omarchy agent menu.", agent=AGENTS[agent]))
            return False
        model, effort = self.selection()
        command = external_command(agent, model=model, effort=effort)
        if command[0] == agent:
            command[0] = self.executables[agent]
        self.external_prompt = prompt
        self.external_prompt_area.set_visible(True)
        if not self.ensure_vte():
            try:
                terminal(command)
            except OSError as error:
                self.failure(str(error))
                return False
            self.finish_activity("external_unverified")
            self.status.set_text(tr('Opened in terminal. Copy and paste the request.'))
            return True
        self.content.set_visible_child_name("terminal")
        self.vte.reset(True, True)
        self.locations["workspace"].mkdir(parents=True, exist_ok=True)
        self.busy = True
        self.update_buttons()
        environment = dict(os.environ)
        environment["TERM"] = "xterm-256color"
        if agent == "hermes":
            environment.pop("HERMES_SESSION_SOURCE", None)
        def spawned(term, pid, error, _data=None):
            self.busy = False
            if error:
                self.failure(str(error))
                return
            self.terminal_pid = pid
            self.status.set_text(tr('Copy and paste the request into {agent}.', agent=AGENTS[agent]))
            self.update_buttons()
            self.vte.grab_focus()
        self.vte.spawn_async(
            pty_flags=Vte.PtyFlags.DEFAULT, working_directory=str(self.locations["workspace"]),
            argv=command, envv=[f"{k}={v}" for k, v in environment.items()],
            spawn_flags=GLib.SpawnFlags.SEARCH_PATH, child_setup=None,
            timeout=-1, cancellable=None, callback=spawned,
        )
        return True

    def ensure_vte(self):
        if self.vte:
            return True
        global Vte
        try:
            gi.require_version("Vte", "3.91")
            from gi.repository import Vte
        except (ValueError, ImportError):
            return False
        self.vte = Vte.Terminal()
        self.vte.set_scrollback_lines(10000)
        self.vte.set_hexpand(True)
        self.vte.set_vexpand(True)
        self.vte.connect("child-exited", self.child_exited)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.terminal_key)
        self.vte.add_controller(keys)
        terminal_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.EXTERNAL,
                                            vscrollbar_policy=Gtk.PolicyType.EXTERNAL)
        terminal_scroll.set_child(self.vte)
        self.content.add_named(terminal_scroll, "terminal")
        self.theme.previous = None
        self.theme.refresh()
        return True

    def terminal_key(self, _controller, key, _code, state):
        shortcut = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
        if state & shortcut == shortcut:
            if key in (Gdk.KEY_C, Gdk.KEY_c):
                self.vte.copy_clipboard_format(Vte.Format.TEXT)
                return True
            if key in (Gdk.KEY_V, Gdk.KEY_v):
                self.vte.paste_clipboard()
                return True
        return False

    def child_exited(self, _terminal, status):
        self.queue_paused = True
        self.finish_activity("external_unverified")
        self.terminal_pid = None
        self.busy = False
        self.status.set_text(tr("Session ended · {status}", status=status))
        self.input_area.set_sensitive(True)
        self.update_buttons()
        GLib.idle_add(self.quit_if_idle)

    def open_terminal(self):
        # A companion shell never attaches a second writer to an active session.
        terminal([os.environ.get("SHELL", "/bin/bash")])

    def resume_in_terminal(self):
        if self.busy or self.terminal_pid or self.delivery_pending or self.current_queue() or not self.thread_id:
            return
        self.close_client()
        if self.agent() == "claude":
            terminal([self.executables["claude"], "--permission-mode", self.permission_mode(),
                      "--resume=" + self.thread_id])
        elif self.agent() == "codex":
            mode = self.settings.get("permissions", "auto")
            flags = (["--approve-for-me"] if mode == "auto" else
                     ["--sandbox", "read-only" if mode == "read" else "workspace-write",
                      "--ask-for-approval", "never" if mode == "read" else "on-request"])
            terminal(["codex", *flags, "resume", self.thread_id])
        self.dismiss()

    def close_client(self, background=False):
        self.client_epoch += 1
        client, self.client = self.client, None
        self.ready = self.thread_loaded = False
        if client:
            if background:
                closing = threading.Thread(target=client.close)
                self.closing_clients.append(closing)
                closing.start()
            else:
                client.close()

    def update_attention(self, force=False):
        waiting = bool(self.question_windows)
        opened = self.get_visible()
        # Seeing the panel, or the agent working again, clears the finished mark.
        finished = "" if opened or waiting or self.busy else self.attention_finished
        if (force or waiting != self.attention_waiting or opened != self.attention_opened
                or finished != self.attention_finished
                or ((waiting or opened) and time.time() - self.attention_updated >= 9)):
            self.attention_waiting = waiting
            self.attention_opened = opened
            self.attention_finished = finished
            self.attention_updated = time.time()
            private_write(self.attention_file, {"waiting": waiting, "opened": opened, "finished": finished,
                                               "monitor": self.monitor_name, "updated": self.attention_updated})
        return True

    def note_finished(self, outcome):
        """Mark the bar icon when the agent stops while the panel is hidden.

        Only once nothing is left: no queued request was started, no question
        is open, and no terminal session is running. "failed" outranks "done"
        until the panel is seen."""
        if (self.get_visible() or self.busy or self.delivery_pending or self.terminal_pid
                or self.question_windows):
            return
        if self.attention_finished != "failed":
            self.attention_finished = outcome
        self.update_attention(force=True)

    def clear_questions(self):
        """Close the requests of the turn that ended. A question the agent asked
        without waiting stays until the user answers or closes it."""
        for key, panel in list(self.question_windows.items()):
            if not getattr(panel, "lasting", False):
                panel.destroy()
                del self.question_windows[key]
        self.update_attention(force=True)

    def can_switch_conversation(self):
        return not (self.busy or self.terminal_pid or self.delivery_pending or self.image_pastes or self.question_windows)

    def clear_transcript(self):
        focus = self.get_focus()
        if focus is not None and focus.is_ancestor(self.transcript):
            self.input.grab_focus()  # Not left on a message that is about to go.
        self.messages, self.cards, self.message_entries, self.tool_items = [], {}, {}, {}
        if self.reply_body:
            self.reply_body.set_choices_enabled(False)
        self.reply_body = None
        self.external_prompt = ''
        self.external_prompt_area.set_visible(False)
        while self.transcript.get_first_child():
            self.transcript.remove(self.transcript.get_first_child())

    def start_new_chat(self):
        """The header's New chat opens the empty conversation, whichever tab is showing."""
        if self.new_chat():
            self.show_page("chat")

    def new_chat(self):
        if not self.can_switch_conversation():
            return False
        self.save_conversation()
        self.queue_paused = False
        self.close_client()
        self.settings.get('conversation_names', {}).pop(self.agent(), None)
        self.history_ids.pop(self.agent(), None)
        self.history_id = None
        self.replay_context = []
        self.sessions = {}
        self.thread_id = None
        self.thread_loaded = False
        self.restore_draft({})
        self.clear_transcript()
        self.save_conversation()
        self.save_settings()
        self.status.set_text(tr('Ready'))
        self.show_idle_content()
        self.update_buttons()
        return True

    def show_history(self):
        if self.history_panel in self.panels:
            return
        self.save_conversation()
        dialog = Panel(self, tr('Conversation history'))
        self.history_panel = dialog
        content = box(spacing=10)
        search = Gtk.SearchEntry(placeholder_text=tr('Search conversations'))
        content.append(search)
        listing = box(spacing=6)
        content.append(listing)
        if not self.can_switch_conversation():
            content.append(label(tr('Finish or stop the current task before switching conversations.'), 'muted'))
        records = self.history.entries()
        def render(*_):
            while listing.get_first_child():
                listing.remove(listing.get_first_child())
            query = search.get_text().casefold().strip()
            for record in records:
                agent_name = ', '.join(AGENTS[a] for a in record['agents']) or tr('Older archive')
                repo = record.get('repository', '')
                if query and query not in (record['name'] + ' ' + agent_name + ' ' + repo).casefold():
                    continue
                current = record['id'] == self.history_id
                row = box(spacing=4)
                title = Gtk.Label(label=record['name'], xalign=0, hexpand=True,
                                  ellipsize=Pango.EllipsizeMode.END, max_width_chars=1)
                row.append(title)
                date = datetime.fromtimestamp(record['updated_at']).strftime('%d/%m/%Y %H:%M')
                details = agent_name + ' · ' + date
                if current:
                    details += ' · ' + tr('Current conversation')
                elif not record.get('thread_id'):
                    details += ' · ' + tr('Continue from saved transcript')
                detail = Gtk.Label(label=details, xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1)
                detail.add_css_class('muted')
                row.append(detail)
                button = Gtk.Button(child=row, tooltip_text=record['name'] + ('\n' + repo if repo else ''))
                button.set_sensitive(current or self.can_switch_conversation())
                button.connect('clicked', lambda _, key=record['id']: self.open_conversation(key)
                               and self.show_page('chat'))
                listing.append(button)
            if not listing.get_first_child():
                listing.append(label(tr('No conversations found.'), 'muted'))
        search.connect('search-changed', render)
        render()
        dialog.set_content(content)
        dialog.present()
        search.grab_focus()

    def open_conversation(self, identifier):
        if identifier == self.history_id:
            if self.history_panel in self.panels:
                self.history_panel.destroy()
            return True
        if not self.can_switch_conversation():
            self.status.set_text(tr('Finish or stop the current task before switching conversations.'))
            return False
        record = self.history.get(identifier)
        if record is None:
            self.status.set_text(tr('This conversation is no longer available.'))
            return False
        self.save_conversation()
        agent = record.get('agent')
        if agent not in NATIVE_AGENTS:
            agent = self.agent() if self.agent() in NATIVE_AGENTS else 'codex'
        self.opening_conversation = True  # Selecting its agent must not carry the current conversation over.
        try:
            self.agent_select.set_selected(self.agent_ids.index(agent))
        finally:
            self.opening_conversation = False
        self.close_client()
        if self.history_panel in self.panels:
            self.history_panel.destroy()
        self.history_id = record['id']
        self.history_ids[agent] = self.history_id
        self.sessions = conversation_sessions(record)
        self.thread_id = self.sessions.get(agent)
        self.thread_ids[agent] = self.thread_id
        self.thread_loaded = False
        # Older messages carry no agent; they were exchanged with the agent the conversation was saved under.
        origin = record.get('agent') if record.get('agent') in AGENTS else agent
        messages = [{**m, 'agent': m.get('agent') or origin} for m in record['messages']]
        pending = record.get('replay_context') if record.get('agent') == agent else None
        self.replay_context = pending or unseen_messages(messages, agent, bool(self.thread_id))
        if record.get('repository'):
            self.settings.update(repository=record['repository'], branch=record.get('branch', ''))
        if record.get('selection'):
            self.settings.setdefault('selections', {})[agent] = record['selection']
            self.render_models()
        self.settings.setdefault('conversation_names', {})[agent] = {
            'name': record['name'], 'thread_id': self.thread_id}
        self.clear_transcript()
        for message in messages:
            self.add_message(message['role'], message['text'], save=False, agent=message['agent'],
                             choices_answered=message.get('choices_answered', False), images=message.get('images', []),
                             publish=message.get('publish', False))
        self.restore_draft(record.get('draft', {}))
        self.queue_paused = bool(self.current_queue())
        self.save_conversation()
        self.save_settings()
        self.show_idle_content()
        self.update_buttons()
        self.scroll.to_end(force=True)
        self.status.set_text(tr('Conversation restored.') if self.thread_id else
                             tr('Your next message will start a new session using this saved transcript.'))
        self.input.grab_focus()
        return True

    def setup(self):
        if self.history_panel in self.panels:
            self.history_panel.destroy()
        locked = bool(self.busy or self.terminal_pid or self.delivery_pending or self.current_queue())
        if self.setup_panel in self.panels:
            return False
        dialog = TabPanel(self, "settings")
        self.setup_panel = dialog
        content = box(spacing=0)
        content.add_css_class("settings-page")
        content.set_margin_end(10)  # Keep fields clear of the overlay scrollbar.
        dialog.set_content(content)
        groups = {}
        def section(text, value="", first=False):
            # Like Omarchy's own panels: an uppercase heading with its value on the
            # right, and a divider between sections rather than between every row.
            block = box(spacing=0)
            block.add_css_class("settings-section")
            if first:
                block.add_css_class("first")
            heading = box(False, 8)
            heading.add_css_class("settings-heading")
            name = label(text.upper(), "feature-group")
            name.set_selectable(False)
            name.set_wrap(False)
            name.set_hexpand(True)
            heading.append(name)
            if value:
                shown = label(value.upper(), "settings-value")
                shown.set_selectable(False)
                shown.set_wrap(False)
                shown.set_xalign(1)
                heading.append(shown)
            block.append(heading)
            group = box(spacing=0)
            group.add_css_class("settings-group")
            block.append(group)
            content.append(block)
            groups["current"] = group
        def item(*widgets, spacing=6):
            row = box(spacing=spacing)
            row.add_css_class("settings-item")
            for widget in widgets:
                row.append(widget)
            groups["current"].append(row)
            return row
        def link_button(text, *, start=True):
            button = Gtk.Button(label=text, halign=Gtk.Align.START if start else Gtk.Align.FILL)
            button.add_css_class("flat")
            button.add_css_class("link-action")
            button.add_css_class("inline-link")
            return button
        configured = self.settings.get("repository", "").rstrip("/").removesuffix(".git")
        section(tr('Repository'), configured.rsplit("/", 1)[-1].rsplit(":", 1)[-1] if configured else "", first=True)
        repository = Gtk.Entry(placeholder_text=tr('owner/dotfiles'))
        repository.set_text(self.settings.get("repository", ""))
        item(self.control(tr('Repository for saving your settings'), repository))
        branch = Gtk.Entry(placeholder_text=tr('Default branch'))
        branch.set_text(self.settings.get("branch", ""))
        item(self.control(tr('Branch'), branch))
        error_label = label("", "settings-error")
        error_label.set_visible(False)
        is_claude = self.agent() == 'claude'
        modes = list(CLAUDE_PERMISSION_MODES) if is_claude else ["auto", "ask", "read"]
        mode = dropdown([tr('Auto review'), tr('Ask for approval'), tr('Accept edits'), tr('Plan mode')]
                        if is_claude else [tr('Auto review'), tr('Ask for approval'), tr('Read only')])
        current_mode = self.permission_mode()
        mode.set_selected(modes.index(current_mode) if current_mode in modes else 0)
        def save(create=False, review_existing=False):
            try:
                value = repository_url(repository.get_text())
                branch_value = branch.get_text().strip()
                if branch_value.startswith("-") or any(c.isspace() for c in branch_value):
                    raise ValueError(tr('Invalid branch.'))
            except ValueError as error:
                error_label.set_text(str(error))
                error_label.set_visible(True)
                return
            changed = value != self.settings.get("repository") or branch_value != self.settings.get("branch", "")
            if changed:
                self.new_chat()
            self.settings.update(repository=value, branch=branch_value)
            if self.agent() in NATIVE_AGENTS:
                self.settings['claude_permissions' if is_claude else 'permissions'] = modes[mode.get_selected()]
            self.thread_loaded = False
            self.save_settings()
            dialog.destroy()
            if create:
                self.submit(tr('Create my configuration repository'), create=True)
            elif review_existing:
                self.submit(tr('Review my existing customizations'), review_existing=True)
        buttons = box(False, 10)
        existing = Gtk.Button(label=tr('Use repository'))
        existing.add_css_class("suggested-action")
        existing.connect("clicked", lambda *_: save())
        create = link_button(tr('Create repository'))
        create.set_tooltip_text(tr('Ask the agent to create the repository entered above. This address is saved for future syncs.'))
        create.connect("clicked", lambda *_: save(True))
        buttons.append(existing)
        buttons.append(create)
        item(buttons, error_label)
        section(tr('Agent'), AGENTS[self.agent()])
        if self.model_info.get_parent():
            self.model_info.get_parent().remove(self.model_info)
        item(self.model_info)
        permissions = self.control(tr('Claude permissions') if is_claude else tr('Codex permissions'), mode)
        permissions_item = item(permissions)
        permissions_item.set_visible(self.agent() in NATIVE_AGENTS)
        resume = link_button(tr('Continue conversation in terminal'))
        resume.set_sensitive(not locked and bool(self.thread_id) and self.agent() in NATIVE_AGENTS)
        resume.connect("clicked", lambda *_: self.resume_in_terminal())
        item(resume)
        section(tr('Existing customizations'))
        hint = label(tr('Find portable changes already on this machine and choose what to save to your repository.'), "feature-subtitle")
        review = link_button(tr('Review existing customizations'))
        review.set_tooltip_text(tr('Find portable changes already on this machine and choose what to save to your repository.'))
        review.set_sensitive(not locked and bool(self.executables[self.agent()]))
        review.connect('clicked', lambda *_: save(review_existing=True))
        item(hint, review, spacing=2)
        version = RUNNING_VERSION
        if version:
            section(tr('About'), 'v' + version)
            version_row = box(False, 8)
            footer = label('Omarchy Settings Sync', None, selectable=True)
            footer.set_wrap(False)
            footer.set_hexpand(True)
            version_row.append(footer)
            repository_link = Gtk.LinkButton(uri='https://github.com/JohanKRS/omarchy-settings-sync', label='GitHub')
            repository_link.set_tooltip_text(tr('Project repository'))
            repository_link.add_css_class('flat')
            repository_link.add_css_class('link-action')
            repository_link.connect("activate-link", lambda button: self.open_link(button.get_uri()))
            version_row.append(repository_link)
            item(version_row)
            automatic = box(False, 8)
            automatic_label = label(tr('Update automatically'))
            automatic_label.set_hexpand(True)
            automatic.append(automatic_label)
            automatic_switch = Gtk.Switch(active=self.settings.get("auto_update", AUTOMATIC), valign=Gtk.Align.CENTER)
            automatic_switch.set_tooltip_text(tr('Install new GitHub releases of this plugin when the panel is idle. A release can be newer than the version the Omarchy Marketplace reviewed.'))
            automatic_switch.update_property([Gtk.AccessibleProperty.LABEL], [tr('Update automatically')])
            def automatic_changed(widget, _):
                self.settings["auto_update"] = widget.get_active()
                self.save_settings()
            automatic_switch.connect("notify::active", automatic_changed)
            automatic.append(automatic_switch)
            self.update_label = label("", "feature-subtitle")
            update_actions = box(False, 12)
            check = link_button(tr('Check now'))
            check.connect("clicked", lambda *_: self.check_updates(force=True, restart=True))
            update_actions.append(check)
            self.update_now = link_button(tr('Update now'))
            self.update_now.connect("clicked", lambda *_: self.check_updates(force=True, install=True, restart=True))
            update_actions.append(self.update_now)
            item(automatic, self.update_label, update_actions, spacing=4)
            self.refresh_update_status()
            self.settings_about = content
        if locked:
            for widget in (repository, branch, mode, existing, create):
                widget.set_sensitive(False)
            error_label.set_text(tr('Finish the task and send or remove queued messages before changing settings.'))
            error_label.set_visible(True)
        dialog.present()
        return False

    def close_window(self, *_):
        self.dismiss()
        return True


class Application(Gtk.Application):
    def __init__(self, application_id="org.omarchy.AgentSettings"):
        super().__init__(application_id=application_id,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.window = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        action = Gio.SimpleAction.new("panel", GLib.VariantType.new("as"))
        action.connect("activate", lambda _action, arguments: self.handle_arguments(arguments.unpack()))
        self.add_action(action)

    def do_activate(self):
        if not self.window:
            self.window = SettingsWindow(self)
        self.window.present()

    def do_command_line(self, command_line):
        return self.handle_arguments(command_line.get_arguments())

    def handle_arguments(self, arguments):
        if "--hide" in arguments:
            if self.window:
                self.window.hidden_by_bar = True
                self.window.dismiss()
            return 0
        if "--quit" in arguments:
            if self.window and (self.window.busy or self.window.terminal_pid or self.window.question_windows or self.window.delivery_pending):
                return 1
            if self.window:
                self.window.save_conversation()
                self.window.save_settings()
                if self.window.client:
                    self.window.client.close()
            self.quit()
            return 0
        options = dict(arg[2:].split("=", 1) for arg in arguments if arg.startswith("--") and "=" in arg)
        if self.window and self.window.get_visible() and "--toggle" in arguments and "--sync" not in arguments:
            self.window.dismiss()
            return 0
        if not self.window:
            self.window = SettingsWindow(self)
        try:
            self.window.place_popup(
                options.get("monitor", ""), float(options["anchor-x"]) if "anchor-x" in options else None,
                options.get("edge", "top"), int(options.get("bar-size", 26)),
            )
        except ValueError:
            return 1
        self.window.present()
        if "--sync" in arguments:
            GLib.idle_add(self.window.sync)
        elif "--settings" in arguments and not self.window.panels:
            GLib.idle_add(self.window.setup)
        return 0


if __name__ == "__main__":
    raise SystemExit(Application().run(sys.argv))
