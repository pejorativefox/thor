# -*- coding: utf-8 -*-
"""Formatting, quick fixes and applying workspace edits.

Part of ``CSharpManager``, which owns all the state used here.
"""

from __future__ import annotations

import logging
import os

from .common import (
    Gtk,
    buffer_text,
    doc_path,
    intel,
    roslyn_mod,
)

logger = logging.getLogger(__name__)


class EditsMixin:
    # -- formatting / code actions -----------------------------------
    def _format_doc_path(self, path: str) -> None:
        if not self._roslyn_ready():
            self._warn_completion_once(
                f"nav-not-ready-{getattr(self.roslyn, 'state', '?')}",
                f"Roslyn server is {getattr(self.roslyn, 'state', '?')!r}; format skipped for {path}.",
                "Roslyn not ready — format unavailable yet.",
            )
            return
        self._flush_completion_doc(path)
        doc = self._find_doc(path)
        if doc is None:
            return
        params = {
            "textDocument": {"uri": roslyn_mod.file_uri(path)},
            "options": {"tabSize": 4, "insertSpaces": True},
        }
        self.roslyn.request("textDocument/formatting", params, lambda m: self._on_format_response(path, m))

    @staticmethod
    def _verified_ops(ops: list, length: int, what: str) -> list:
        """Drop edit ops whose ranges no longer fit ``length`` chars.

        LSP edits are computed against older buffer text; the user may
        have typed since. Out-of-bounds or reversed ranges are dropped
        with a debug log instead of corrupting the buffer. Callers apply
        the survivors end-first (``text_edits_to_ops`` order) so earlier
        offsets stay valid.
        """
        good = []
        for op in ops or []:
            try:
                s, e = int(op.start), int(op.end)
            except (TypeError, ValueError, AttributeError) as ex:
                logger.debug(f"{what}: dropping op with bad offsets: {ex!r}")
                continue
            if not (0 <= s <= e <= length):
                logger.debug(f"{what}: dropping op {s}-{e} outside 0-{length}")
                continue
            good.append(op)
        return good

    def _on_format_response(self, path: str, message: dict) -> None:
        doc = self._find_doc(path)
        if doc is None:
            return
        edits = (message or {}).get("result") or []
        if not edits:
            if self.output is not None:
                self.output.set_status("Already formatted.")
            return
        ops = intel.text_edits_to_ops(edits, buffer_text(doc))
        if not ops:
            return
        # Re-read: the buffer may have moved since the request. Ranges
        # are re-anchored against current text; stale ones are dropped.
        current = buffer_text(doc)
        ops = self._verified_ops(ops, len(current), "format")
        if not ops:
            logger.debug("format: all ops stale, nothing applied")
            return
        try:
            doc.begin_user_action()
            for op in ops:
                start = doc.get_iter_at_offset(max(0, op.start))
                end = doc.get_iter_at_offset(max(0, op.end))
                doc.delete(start, end)
                doc.insert(doc.get_iter_at_offset(max(0, op.start)), op.new_text)
            doc.end_user_action()
            if self.output is not None:
                self.output.set_status("Document formatted.")
        except Exception as e:
            logger.debug(f"format apply failed: {e!r}")
            try:
                doc.end_user_action()
            except Exception as ce:
                logger.debug(f"format cleanup failed: {ce!r}")

    def _on_code_action_request(self, _tracker, path: str, line: int, char: int) -> None:
        if not self._roslyn_ready():
            return
        uri = roslyn_mod.file_uri(path)
        diags_raw = []
        for diag in self.diagnostics.get(uri, []):
            if diag.line == line:
                diags_raw.append(
                    {
                        "range": {
                            "start": {"line": diag.line, "character": diag.character},
                            "end": {"line": diag.line, "character": diag.character},
                        },
                        "severity": diag.severity,
                        "message": diag.message,
                    }
                )
        params = intel.position_params(path, line, char)
        params["context"] = {"diagnostics": diags_raw}
        self.roslyn.request("textDocument/codeAction", params, lambda m: self._on_code_actions(path, m))

    def _on_code_actions(self, path: str, message: dict) -> None:
        actions = intel.parse_code_actions(message)
        if not actions:
            if self.output is not None:
                self.output.set_status("No quick fixes available.")
            return
        menu = Gtk.Menu()
        for action in actions[:12]:
            item = Gtk.MenuItem.new_with_label(action.title)
            item.connect("activate", lambda _i, a=action: self._apply_code_action(path, a))
            menu.append(item)
        menu.show_all()
        try:
            menu.popup_at_pointer(None)
        except Exception as e:
            logger.debug(f"code action menu failed: {e!r}")

    def _apply_code_action(self, path: str, action) -> None:
        if action.edit:
            self._apply_workspace_edit(action.edit)
        elif action.needs_resolve:
            self.roslyn.request(
                "codeAction/resolve", {"title": action.title, "data": action.data, "kind": action.kind},
                lambda m: self._apply_resolved_action(path, m),
            )
        elif action.command:
            cmd = action.command
            self.roslyn.request(
                "workspace/executeCommand",
                {"command": cmd.get("command", ""), "arguments": cmd.get("arguments", [])},
                lambda m: self._status_from_command(m),
            )
        else:
            if self.output is not None:
                self.output.set_status(f"No edit for: {action.title}")

    def _apply_resolved_action(self, path: str, message: dict) -> None:
        result = (message or {}).get("result") or {}
        edit = result.get("edit")
        if edit:
            self._apply_workspace_edit(edit)
        else:
            command = result.get("command")
            if command:
                self.roslyn.request(
                    "workspace/executeCommand",
                    {"command": command.get("command", ""), "arguments": command.get("arguments", [])},
                    lambda m: self._status_from_command(m),
                )

    def _status_from_command(self, message: dict) -> None:
        if self.output is None:
            return
        if (message or {}).get("error"):
            self.output.set_status(f"Command failed: {(message.get('error') or {}).get('message', '?')}")
        else:
            self.output.set_status("Command applied.")

    def _apply_workspace_edit(self, edit: dict) -> None:
        texts: dict[str, str] = {}
        try:
            for doc in self.window.get_documents():
                p = doc_path(doc)
                if p:
                    texts[roslyn_mod.file_uri(p)] = buffer_text(doc)
        except Exception as e:
            logger.debug(f"workspace edit doc scan failed: {e!r}")
        ops_by_uri = intel.workspace_edit_to_ops(edit, texts)
        applied = 0
        for uri, ops in ops_by_uri.items():
            if not ops:
                continue
            fpath = intel.uri_to_path(uri)
            doc = self._find_doc(fpath)
            try:
                if doc is not None:
                    current = buffer_text(doc)
                    ops = self._verified_ops(ops, len(current), f"workspace-edit {fpath}")
                    if not ops:
                        logger.debug(f"workspace edit: all ops stale for {fpath}")
                        continue
                    doc.begin_user_action()
                    for op in ops:
                        start = doc.get_iter_at_offset(max(0, op.start))
                        end = doc.get_iter_at_offset(max(0, op.end))
                        doc.delete(start, end)
                        doc.insert(doc.get_iter_at_offset(max(0, op.start)), op.new_text)
                    doc.end_user_action()
                    applied += 1
                elif fpath and os.path.isfile(fpath):
                    with open(fpath, "r", encoding="utf-8") as f:
                        current = f.read()
                    ops = self._verified_ops(ops, len(current), f"workspace-edit {fpath}")
                    if not ops:
                        logger.debug(f"workspace edit: all ops stale for {fpath}")
                        continue
                    new_text = intel.apply_ops_to_text(current, ops)
                    with open(fpath, "w", encoding="utf-8") as f:
                        f.write(new_text)
                    applied += 1
            except OSError as e:
                logger.debug(f"workspace edit file failed for {fpath}: {e!r}")
                try:
                    if doc is not None:
                        doc.end_user_action()
                except Exception as ce:
                    logger.debug(f"workspace edit cleanup failed: {ce!r}")
            except Exception as e:
                logger.debug(f"workspace edit apply failed for {fpath}: {e!r}")
                try:
                    if doc is not None:
                        doc.end_user_action()
                except Exception as ce:
                    logger.debug(f"workspace edit cleanup failed: {ce!r}")
        if self.output is not None:
            self.output.set_status(f"Applied edits to {applied} file(s).")
