# -*- coding: utf-8 -*-
"""Requesting, showing and applying code completions.

Part of ``CSharpManager``, which owns all the state used here.
"""

from __future__ import annotations

import logging

from .common import (
    COMMIT_CHARS,
    GLib,
    Gdk,
    NAV_KEYS,
    _GTKSOURCE_AVAILABLE,
    buffer_text,
    cursor_offset,
    doc_path,
    gs_mod,
    intel,
    roslyn_mod,
)

logger = logging.getLogger(__name__)


class CompletionMixin:
    # -- GtkSource framework completion (preferred, wordcompletion-style)
    def _use_framework(self) -> bool:
        try:
            return bool(_GTKSOURCE_AVAILABLE and self._gs_provider is not None)
        except Exception:
            return False

    def _setup_framework_completion(self) -> None:
        if not _GTKSOURCE_AVAILABLE:
            return
        try:
            if self._gs_provider is None:
                self._gs_provider = gs_mod.RoslynCompletionProvider(
                    is_ready=self._roslyn_ready,
                    resolve_path=self._gs_resolve_path,
                    send_request=self._gs_send_request,
                    flush_doc=self._flush_completion_doc,
                )
            if self.tracker is not None:
                self.tracker.framework_completion = True
            self._ensure_gs_providers()
            self._connect(self.window, "tab-added", lambda *_a: self._ensure_gs_providers())
            self._connect(
                self.window, "active-tab-changed", lambda *_a: self._ensure_gs_providers()
            )
        except Exception as e:
            logger.debug(f"framework completion setup failed: {e!r}")
            self._gs_provider = None

    def _ensure_gs_providers(self) -> None:
        if not self._use_framework():
            return
        try:
            gs_mod.attach_to_views(self.window, self._gs_provider, self._gs_attached)
        except Exception as e:
            logger.debug(f"completion provider attach failed: {e!r}")

    def _warn_completion_once(self, key: str, message: str, status: str = "") -> None:
        if self._completion_warned == key:
            return
        self._completion_warned = key
        try:
            logger.error(f"completion unavailable: {message}")
        except Exception:
            pass  # logging itself failed; nothing left to report with
        if status and self.output is not None:
            try:
                self.output.set_status(status)
            except Exception as e:
                logger.debug(f"completion warn status failed: {e!r}")

    def _gs_resolve_path(self, buf) -> str | None:
        """Map a buffer to its .cs path (None for anything else)."""
        try:
            direct = doc_path(buf)
            if direct and direct.endswith(".cs"):
                return direct
        except Exception as e:
            logger.debug(f"gs resolve direct failed: {e!r}")
        try:
            for doc in self.window.get_documents():
                try:
                    # Identity first, then path equality. Never hash(doc):
                    # hashes collide across buffers and are not identity.
                    same = doc is buf
                    if not same:
                        try:
                            same = doc_path(doc) == doc_path(buf) and doc_path(doc) is not None
                        except Exception:
                            same = False
                    if same:
                        path = doc_path(doc)
                        return path if (path and path.endswith(".cs")) else None
                except Exception as e:
                    logger.debug(f"gs resolve doc failed: {e!r}")
                    continue
        except Exception as e:
            logger.debug(f"gs resolve scan failed: {e!r}")
        return None

    def _gs_send_request(self, method: str, params: dict, callback):
        try:
            request_id = self.roslyn.request(method, params, callback)
        except Exception as e:
            logger.debug(f"framework completion request failed: {e!r}")
            return None
        if request_id is None:
            self._warn_completion_once(
                f"send-{getattr(self.roslyn, 'state', '?')}",
                f"{method} not sent: Roslyn server is {getattr(self.roslyn, 'state', '?')!r}.",
                "Roslyn not running — completion unavailable. Refresh to restart.",
            )
        return request_id

    def _flush_completion_doc(self, path: str) -> None:
        """Synchronously push the buffer to Roslyn before a completion query.

        didChange is normally debounced 400ms; VSCode sends the latest
        text before completing. Best-effort: missing doc/server is fine.
        """
        try:
            if getattr(self.roslyn, "state", "") != "ready":
                return
            if not path.endswith(".cs"):
                return
            doc = self._find_doc(path)
            if doc is None:
                return
            text = buffer_text(doc)
            version = self._doc_versions.get(path, 0) + 1
            self._doc_versions[path] = version
            try:
                known = roslyn_mod.file_uri(path) in self.roslyn.open_docs
            except Exception:
                known = False
            if known:
                self.roslyn.did_change(path, version, text)
            else:
                self.roslyn.did_open(path, "csharp", version, text)
        except Exception as e:
            logger.debug(f"completion flush failed: {e!r}")

    def _show_framework_completion(self) -> bool:
        """Force the GtkSource popup open (explicit invoke, VSCode Ctrl+Space)."""
        try:
            if not self._use_framework():
                self._warn_completion_once(
                    "no-framework",
                    "GtkSource completion unavailable; install gir1.2-gtksource-4.",
                    "Completion unavailable (no GtkSource).",
                )
                return False
            if not self._roslyn_ready():
                self._warn_completion_once(
                    f"not-ready-{getattr(self.roslyn, 'state', '?')}",
                    f"Roslyn server is {getattr(self.roslyn, 'state', '?')!r}; invoke ignored.",
                    "Roslyn not ready — completion unavailable yet.",
                )
                return False
            view = self._safe(lambda: self.window.get_active_view())
            if view is None:
                return False
            opened = bool(gs_mod.show_completion(view, self._gs_provider))
            logger.debug(f"completion show: opened={opened}")
            if not opened:
                self._warn_completion_once(
                    "show-failed",
                    "GtkSource completion.start() refused the request.",
                    "Completion popup would not open.",
                )
            return opened
        except Exception as e:
            logger.debug(f"completion show failed: {e!r}")
            return False

    def _completion_visible(self) -> bool:
        try:
            return bool(self.completion_popup is not None and self.completion_popup.get_visible())
        except Exception:
            return False

    def _on_completion_request(self, _tracker, path: str, line: int, char: int, trigger: str) -> None:
        logger.debug(f"completion-request: path={path} line={line} char={char} trigger={trigger} "
              f"ready={self._roslyn_ready()} framework={self._use_framework()}")
        if not self._roslyn_ready():
            self._warn_completion_once(
                f"not-ready-{getattr(self.roslyn, 'state', '?')}",
                f"Roslyn server is {getattr(self.roslyn, 'state', '?')!r}; completion skipped for {path}.",
                "Roslyn not ready — completion unavailable yet.",
            )
            return
        try:
            self._completion_warned = ""
        except Exception:
            pass
        if self._use_framework():
            # GtkSource interactive activation already populated on every
            # keystroke; the tracker no longer emits auto triggers in this
            # mode. Only explicit invokes arrive here (fallback key
            # bindings / menus): force the popup open at the cursor.
            if trigger == "invoke":
                self._show_framework_completion()
            return
        doc = self._find_doc(path)
        if doc is None:
            return
        if self.completion_popup is None:
            return
        # Live filtering: the list is already up and the user typed another
        # word char -> just narrow locally, no new LSP round-trip.
        if self._completion_visible() and trigger.startswith("auto:"):
            try:
                self._refilter_completion()
            except Exception as e:
                logger.debug(f"completion refilter failed: {e!r}")
            return
        # VSCode pops the list on the first identifier char; a visible
        # list is already handled (refilter) above, so always request.
        if trigger.startswith("auto:"):
            trigger_kind, trigger_char = 1, None
        else:
            trigger_kind = 1 if trigger == "invoke" else 2
            trigger_char = trigger if len(trigger) == 1 else None
        params = intel.position_params(path, line, char)
        params["context"] = {
            "triggerKind": trigger_kind,
            "triggerCharacter": trigger_char,
        }
        pending = {"path": path, "line": line, "char": char}
        self._pending_completion = pending

        def _on_response(message: dict, _pending=pending) -> None:
            # Two requests can be in flight while the user types: an older
            # answer must not consume (or render into) a newer request's slot.
            if self._pending_completion is not _pending:
                logger.debug("fallback completion: dropped stale response")
                return
            self._on_completion_response(message)

        if self.roslyn.request("textDocument/completion", params, _on_response) is None:
            if self._pending_completion is pending:
                self._pending_completion = None

    def _on_completion_response(self, message: dict) -> None:
        pending, self._pending_completion = self._pending_completion, None
        if pending is None or self.completion_popup is None:
            logger.debug(f"fallback completion: dropped (pending={pending is not None}, "
                  f"popup={self.completion_popup is not None})")
            return
        if message.get("error"):
            logger.debug(f"fallback completion error: {message.get('error')}")
            return
        path = pending["path"]
        doc = self._find_doc(path)
        if doc is None:
            logger.debug(f"fallback completion: no buffer for {path}")
            return
        text = buffer_text(doc)
        # The buffer may have moved while Roslyn answered; parse against the
        # request offset but filter against what is typed NOW.
        offset = intel.position_to_offset(text, pending["line"], pending["char"])
        items = intel.parse_completion(message, text, offset)
        logger.debug(f"fallback completion: {len(items)} items for {path}")
        if not items:
            return
        try:
            cur_offset = cursor_offset(doc)
            prefix, _start = intel.prefix_at(text, cur_offset)
            cur_line, cur_char = intel.offset_to_position(text, cur_offset)
        except Exception:
            prefix, cur_line, cur_char = "", pending["line"], pending["char"]
        view = self._safe(lambda: self.window.get_active_view())
        if view is None:
            return
        self.completion_popup.set_items(items, prefix)
        if not self.completion_popup.has_items():
            return  # typed past every match while waiting: stay hidden
        self.completion_popup.show_at_view(view, cur_line, cur_char)
        self._hook_completion_forward(view)
        self._pending_completion = {"path": path}

    def _refilter_completion(self) -> None:
        """Narrow the visible list to the identifier at the cursor."""
        self._refilter_scheduled = False
        popup = self.completion_popup
        if popup is None or not self._completion_visible():
            return
        pending = self._pending_completion or {}
        path = pending.get("path") or self._active_path()
        if not path:
            return
        doc = self._find_doc(path)
        if doc is None:
            self._dismiss_completion()
            return
        try:
            text = buffer_text(doc)
            cur_off = cursor_offset(doc)
            prefix, _start = intel.prefix_at(text, cur_off)
        except Exception:
            return
        # Cursor left the word (space, ')', cursor move, ...) -> dismiss,
        # like VSCode. Commit chars are handled pre-insert in
        # _forward_completion_key so they never reach this branch.
        # Exception: right after a member trigger (``Console.|``) the
        # prefix is empty but VSCode shows the full member list.
        if not prefix:
            try:
                prev = text[cur_off - 1] if cur_off > 0 else ""
            except Exception:
                prev = ""
            if prev in (".", "<", "("):
                popup.update_filter("")
                return
            self._dismiss_completion()
            return
        popup.update_filter(prefix)
        if not popup.has_items():
            # Keep the popup up but uncommittable while nothing matches;
            # further typing may match again, Escape/space dismisses.
            pass

    @staticmethod
    def _completion_range(item, text: str, cur: int) -> tuple:
        """(start, end) offsets to replace when applying a completion item.

        Prefers the LSP ``replace`` range, then the ``insert`` range, when
        it still intersects the cursor; otherwise the identifier at the
        cursor (the user typed on while the popup was up). Bounds are
        clamped to the buffer so stale ranges cannot corrupt text.
        """
        fallback_start, fallback_cur = intel.prefix_at(text, cur)[1], cur
        candidates = []
        try:
            candidates.append((int(item.replace_start), int(item.replace_end)))
        except (TypeError, ValueError, AttributeError):
            pass
        try:
            candidates.append((int(item.insert_start), int(item.insert_end)))
        except (TypeError, ValueError, AttributeError):
            pass
        for s, e in candidates:
            if 0 <= s <= cur <= e <= len(text) and e > s:
                return s, e
            if 0 <= s <= cur <= len(text) and e >= cur:
                return s, cur
        logger.debug("completion apply: stored range stale, word fallback")
        return max(0, fallback_start), max(0, fallback_cur)

    def _apply_completion(self, item) -> None:
        pending = self._pending_completion or {}
        path = pending.get("path") or self._active_path()
        if not path:
            return
        doc = self._find_doc(path)
        if doc is None:
            return
        # Prefer the LSP ranges carried by the item (replace, else insert);
        # fall back to the CURRENT word prefix only when the stored range
        # no longer intersects the cursor (stale: the user typed on while
        # filtering, or the buffer changed under the request).
        try:
            text = buffer_text(doc)
            cur = cursor_offset(doc)
        except Exception as e:
            logger.debug(f"completion apply: buffer read failed: {e!r}")
            return
        start, end = self._completion_range(item, text, cur)
        try:
            doc.begin_user_action()
            start_iter = doc.get_iter_at_offset(max(0, start))
            end_iter = doc.get_iter_at_offset(max(0, end))
            doc.delete(start_iter, end_iter)
            at = doc.get_iter_at_offset(max(0, start))
            doc.insert(at, item.insert_text)
            suffix = intel.completion_suffix(getattr(item, "kind", 0), item.insert_text)
            if suffix:
                try:
                    ahead = at.copy()
                    ahead.forward_char()
                    if ahead.get_offset() > at.get_offset():
                        existing = doc.get_text(at, ahead, True)
                    else:
                        existing = ""
                except Exception:
                    existing = ""
                if existing != suffix:
                    doc.insert(at, suffix)
                    if suffix == "(":
                        try:
                            doc.insert(at, ")")
                            doc.place_cursor(
                                doc.get_iter_at_offset(at.get_offset() - 1)
                            )
                        except Exception as e:
                            logger.debug(f"completion pair insert failed: {e!r}")
            doc.end_user_action()
        except Exception as e:
            logger.debug(f"completion apply failed: {e!r}")
            try:
                doc.end_user_action()
            except Exception as e:
                logger.debug(f"completion apply cleanup failed: {e!r}")
        self._dismiss_completion()

    def _dismiss_completion(self) -> None:
        popup, self._pending_completion = self.completion_popup, None
        self._disconnect_completion_forward()
        if popup is not None:
            try:
                # disconnect first so the hide() emission cannot recurse.
                popup.hide()
            except Exception:
                pass

    def _clear_pending_completion(self) -> None:
        self._pending_completion = None
        self._disconnect_completion_forward()

    def _hook_completion_forward(self, view) -> None:
        """Forward navigation keys from the editor view to a visible popup.

        Guarantees keyboard navigation even when the window manager refuses
        focus to the popup (common on Wayland, occasional on X11).
        """
        self._disconnect_completion_forward()
        try:
            handler_id = view.connect("key-press-event", self._forward_completion_key)
            self._completion_forward = (view, handler_id)
        except Exception as e:
            logger.debug(f"completion forward hook failed: {e!r}")

    def _disconnect_completion_forward(self) -> None:
        hook, self._completion_forward = self._completion_forward, None
        if hook is None:
            return
        view, handler_id = hook
        try:
            view.disconnect(handler_id)
        except Exception:
            pass

    def _schedule_refilter(self) -> None:
        """Refilter after the pending keystroke is inserted/deleted.

        Coalesced: a typing burst would otherwise queue one idle per
        keystroke, each re-snapshotting the whole buffer for a prefix it
        only needs the cursor's line for.
        """
        if getattr(self, "_refilter_scheduled", False):
            return
        try:
            self._refilter_scheduled = True
            GLib.idle_add(self._refilter_completion)
        except Exception:
            self._refilter_scheduled = False
            try:
                self._refilter_completion()
            except Exception:
                pass

    def _forward_completion_key(self, _view, event) -> bool:
        """Editor-view key handling while the popup is visible.

        The editor keeps focus; this runs pre-insert on key-press:
        navigation is consumed, commit chars accept-then-insert (return
        False), plain text falls through and refilters afterwards, and
        cursor-moving / boundary keys dismiss.
        """
        popup = self.completion_popup
        if popup is None:
            return False
        try:
            visible = popup.get_visible()
        except Exception:
            visible = False
        if not visible:
            return False
        try:
            name = Gdk.keyval_name(event.keyval) or ""
        except Exception:
            return False
        if name in NAV_KEYS:
            try:
                consumed = bool(popup.handle_nav_key(name))
                if name == "Escape":
                    self._clear_pending_completion()
                elif name in ("Return", "KP_Enter", "Tab"):
                    # activate_selected() emits item-activated ->
                    # _apply_completion -> _dismiss_completion.
                    pass
                return consumed
            except Exception:
                return False
        # Commit characters: accept the current item first, then let the
        # keystroke insert normally (so '.' chains into member access).
        # VSCode uses the selected item's LSP commitCharacters when it
        # sends any, else the C# defaults.
        try:
            typed = Gdk.keyval_to_unicode(event.keyval)
            char = chr(typed) if typed else ""
        except Exception:
            char = ""
        try:
            commit_chars = popup.selected_commit_chars()
        except Exception:
            commit_chars = COMMIT_CHARS
        if char and char in commit_chars:
            try:
                if popup.has_items():
                    popup.activate_selected()
                else:
                    self._dismiss_completion()
            except Exception:
                pass
            return False
        if name in ("BackSpace", "Delete", "KP_Delete"):
            self._schedule_refilter()
            return False
        if name in ("Left", "KP_Left", "Right", "KP_Right"):
            # Cursor moves -> completion no longer applies (VSCode hides
            # the widget). Home/End are handled above as navigation.
            self._dismiss_completion()
            return False
        if char and intel.is_identifier_char(char):
            # Let it insert; views.py key-release will refilter, but also
            # cover the case where key-release is missed.
            self._schedule_refilter()
            return False
        if char:
            # Punctuation/space/etc ends the session (commit already
            # handled above). Let it insert, then hide.
            try:
                GLib.idle_add(self._dismiss_completion)
            except Exception:
                pass
            return False
        return False
