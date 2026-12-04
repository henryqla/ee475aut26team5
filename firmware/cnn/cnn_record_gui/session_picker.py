"""
File:        session_picker.py
Authors:     Henry (owner); first draft written with Claude
Date:        2026-12-03
Version:     0.1.0
Description: The Record panel's session dropdown (owner, 2026-12-03), in
             place of the old Session text box. The first entry,
             "+ New session…", opens a small dialog that checks the name as
             it is typed; the sessions on disk follow, most recently used
             first, each with its clip count and when its newest clip was
             written. Choosing a session switches to it: Collected clips
             lists it, the top bar counts it, and new clips are saved in it.
             A session made in this run is listed as "new, no clips yet"
             until its first clip makes its folder (an empty folder would
             count as a session for train.py). The list is read again each
             time it opens, so folders copied in meanwhile appear. The mouse
             wheel never changes it (the left column scrolls instead) and it
             never keeps the keyboard, so P / B / N record right after a
             choice. The texts and rules are in record_core.py (unit-tested).
"""

# ============================================================================
# Imports
# ============================================================================

import datetime
from pathlib import Path

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QGridLayout, QLabel,
                             QLineEdit)

from app_styles import AppStyles, apply_dark_title_bar, set_role, set_state
from record_core import (NEW_SESSION_ITEM, new_session_item_text, new_session_problem,
                         session_item_text, session_note, suggested_session_name)
from take_store import TakeStore

# ============================================================================
# Constants
# ============================================================================

# Item data of the "+ New session…" entry (session entries hold their name;
# the separator holds None).
_NEW = "\x00new"

# Narrowest the closed dropdown asks to be, in characters: a long entry is
# cut off rather than widening the left column. The open list is as wide as
# its longest entry.
_MIN_CHARS = 20
_LIST_EXTRA_PX = 32     # Room for the list's margins and scroll bar

_TIP = ("Where new clips are saved, and whose clips Collected clips lists. "
        "Locked while a clip or a long NONE records.")

# ============================================================================
# Classes
# ============================================================================


class NewSessionDialog(QDialog):
    """Asks for a new session's name; Create works only for a name that can be one."""

    def __init__(self, store: TakeStore, parent=None) -> None:
        """
        @param store   Where sessions live (for the "already exists" check).
        @param parent  The window it belongs to.
        """
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("New session")
        self.setMinimumWidth(AppStyles.LEFT_COLUMN_MIN_WIDTH)

        grid = QGridLayout(self)
        grid.setHorizontalSpacing(AppStyles.PANEL_SPACING)
        grid.setVerticalSpacing(AppStyles.NOTE_SPACING)
        grid.setColumnStretch(1, 1)
        grid.addWidget(QLabel("Name"), 0, 0)
        self.name_edit = QLineEdit(suggested_session_name(datetime.date.today()))
        self.name_edit.setPlaceholderText("2026-11-30_car_route1")
        self.name_edit.textChanged.connect(self._check)
        grid.addWidget(self.name_edit, 0, 1)
        hint = set_role(QLabel("Letters, digits, _ and -. Use one session per drive, and keep "
                               "bench and car clips in separate sessions."), "note")
        hint.setWordWrap(True)
        grid.addWidget(hint, 1, 1)
        self.check_label = set_role(QLabel(""), "note")
        self.check_label.setWordWrap(True)
        grid.addWidget(self.check_label, 2, 1)

        buttons = QDialogButtonBox()
        self.create_button = buttons.addButton("Create", QDialogButtonBox.AcceptRole)
        buttons.addButton("Cancel", QDialogButtonBox.RejectRole)
        self.create_button.setDefault(True)        # Enter creates (when allowed)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        grid.addWidget(buttons, 3, 0, 1, 2)

        self.name_edit.setFocus()
        self.name_edit.end(False)                  # Cursor after "2026-12-03_"
        self._check()
        apply_dark_title_bar(self)

    def name(self) -> str:
        """
        @return The typed name, without spaces at either end.
        """
        return self.name_edit.text().strip()

    def _check(self) -> None:
        """Says whether the name can be a new session, and allows Create only then."""
        name = self.name()
        problem = new_session_problem(self.store, name)
        if problem:
            self.check_label.setText("✗  " + problem)
            set_state(self.check_label, "error")
        else:
            folder = Path(self.store.data_dir.name) / name
            self.check_label.setText("✓  New session. Clips go to %s\\" % folder)
            set_state(self.check_label, "ok")
        self.create_button.setEnabled(not problem)

    def accept(self) -> None:
        """Create: only for a name that can be a new session (checked again)."""
        self._check()
        if self.create_button.isEnabled():
            super().accept()


class SessionPicker(QComboBox):
    """The session dropdown. Its note (self.note) is placed by the Record panel."""

    session_chosen = pyqtSignal(str)   # The user chose or created this session

    def __init__(self, store: TakeStore) -> None:
        """
        @param store  Where sessions live.
        """
        super().__init__()
        self.store = store
        self.current = ""                    # The session in use (set by the Record panel)
        self.setFocusPolicy(Qt.NoFocus)      # P / B / N keep recording after a choice
        self.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(_MIN_CHARS)
        self.setToolTip(_TIP)
        self.activated.connect(self._on_activated)   # User choices only, never a rebuild

        # Gray note under the dropdown, hidden when it has nothing to say.
        self.note = set_role(QLabel(""), "note")
        self.note.setWordWrap(True)
        self.note.hide()

    # --------------------------------------------------------------- public

    def set_current(self, name: str) -> None:
        """
        @param name  The session now in use (it may have no folder yet).
        """
        self.current = name
        self.reload(force=True)

    def reload(self, force: bool = False) -> None:
        """
        Lists the sessions on disk again (counts and times change as clips
        are saved, relabeled and deleted) and selects the current one.
        @param force  Redraw even if the list looks open. Without it, a redraw
                      (after a save, say) is skipped while the list is open,
                      so it never changes under the mouse.
        """
        if not force and self.view().isVisible():
            return
        today = datetime.date.today()
        summaries = self.store.session_summaries()
        mine = next((s for s in summaries if s.name == self.current), None)   # None: no folder yet

        self.blockSignals(True)
        self.clear()
        self.addItem(NEW_SESSION_ITEM, _NEW)
        self.setItemData(0, QColor(AppStyles.ACCENT_ARMED), Qt.ForegroundRole)
        self.setItemData(0, "Makes a new session (asks for its name)", Qt.ToolTipRole)
        self.insertSeparator(1)
        if self.current and mine is None:
            self.addItem(new_session_item_text(self.current), self.current)
        for s in summaries:
            self.addItem(session_item_text(s, today), s.name)
        self.setCurrentIndex(self.findData(self.current) if self.current else -1)
        self.blockSignals(False)
        self.view().setMinimumWidth(self.view().sizeHintForColumn(0) + _LIST_EXTRA_PX)

        text = session_note(mine, today) if self.current else ""
        self.note.setText(text)
        set_state(self.note, "warn" if mine is not None and text else "idle")
        self.note.setVisible(bool(text))

    # ------------------------------------------------------------ Qt events

    def showPopup(self) -> None:  # noqa: N802 (Qt name)
        """Opening the list reads the folders again first."""
        self.reload(force=True)
        super().showPopup()

    def wheelEvent(self, event) -> None:  # noqa: N802 (Qt name)
        """
        The wheel never changes the session; the left column scrolls instead.
        @param event  The wheel event (passed on to the parent).
        """
        event.ignore()

    # -------------------------------------------------------------- helpers

    def _on_activated(self, index: int) -> None:
        """
        An entry was chosen in the list.
        @param index  Its index.
        """
        data = self.itemData(index)
        if data == _NEW:
            dialog = NewSessionDialog(self.store, self.window())
            if dialog.exec_() == QDialog.Accepted:
                self.session_chosen.emit(dialog.name())
        elif data and data != self.current:
            self.session_chosen.emit(data)
        # The Record panel has set the new session (or kept the old one on a
        # refusal or Cancel): show whichever is in use, even if the closing
        # list is still fading out.
        self.reload(force=True)
