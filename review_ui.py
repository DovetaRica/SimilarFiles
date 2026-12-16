"""Review one group or recover files from the app's per-folder bins."""
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel,
    QMessageBox, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout,
)

from review import check_selection, destination, process_bin, recycle, stamp, verify, video_choices


def size_text(size):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:,} B" if unit == "B" else f"{size:,.2f} {unit}"
        size /= 1024


def open_path(parent, name, original, folder=False):
    try:
        path = verify(name, original)
        target = path.parent if folder else path
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(target))):
            raise OSError("无法打开，请检查文件关联和驱动器连接。")
    except OSError as exc:
        QMessageBox.warning(parent, "无法打开", str(exc))


def confirm(parent, title, note, names, action):
    box = QDialog(parent)
    box.setWindowTitle(title)
    box.resize(675, 345)
    layout = QVBoxLayout(box)
    message = QLabel(note)
    message.setWordWrap(True)
    message.setTextFormat(Qt.PlainText)
    layout.addWidget(message)
    files = QPlainTextEdit()
    files.setReadOnly(True)
    files.setPlainText("\n\n".join(names))
    layout.addWidget(files)
    buttons = QHBoxLayout()
    buttons.addStretch()
    cancel = QPushButton("取消")
    cancel.setDefault(True)
    cancel.clicked.connect(box.reject)
    buttons.addWidget(cancel)
    proceed = QPushButton(action)
    proceed.setObjectName("danger")
    proceed.setAutoDefault(False)
    proceed.clicked.connect(box.accept)
    buttons.addWidget(proceed)
    layout.addLayout(buttons)
    return box.exec() == QDialog.Accepted


class ReviewDialog(QDialog):
    def __init__(self, parent, names, group=None, *, batches=None):
        super().__init__(parent)
        self.result_data = parent.result
        self.names = names
        self.in_bin = group is None and batches is None
        self.batches = batches or ({} if self.in_bin else {group: names})
        self.is_video = bool(self.batches) and all(self.result_data.files[p][0] == "视频" for p in names)
        self.numbers = {p: n for n, members in self.batches.items() for p in members}
        self.suggestions = {}
        self.stamps = self.result_data.recycled if self.in_bin else self.result_data.stamps
        self.changed = False
        self.restored = False
        title = "应用回收区" if self.in_bin else f"管理第 {group} 组"
        if batches:
            title = f"视频自动选择  ·  {len(batches)} 组"
        self.setWindowTitle(f"{title}  ·  {len(names)} 个文件")
        self.resize(990, 550)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)
        help_text = ("显示本次扫描目录中的回收文件。还原不会覆盖同名文件，永久删除无法撤销。"
                     if self.in_bin else
                     "勾选要删除的文件，至少保留一份。组内可能含间接匹配，请先打开核对。")
        layout.addWidget(QLabel(help_text))
        if self.is_video:
            tools = QHBoxLayout()
            self.auto = QPushButton("自动选择 · 保留高清")
            self.auto.setObjectName("primary")
            self.auto.setAutoDefault(False)
            self.auto.clicked.connect(self.auto_select)
            tools.addWidget(self.auto)
            clear = QPushButton("清空勾选")
            clear.setAutoDefault(False)
            clear.clicked.connect(self.clear_checks)
            tools.addWidget(clear)
            self.advice = QLabel("按总像素数优先，同分辨率比较估算总码率。可手动调整。")
            self.advice.setWordWrap(True)
            self.advice.setObjectName("muted")
            tools.addWidget(self.advice, 1)
            layout.addLayout(tools)
        headers = ["选择" if self.in_bin else "删除", "文件名", "大小",
                   "还原位置" if self.in_bin else "文件信息与原目录"]
        if self.is_video:
            headers.append("处理方式")
        table = self.table = QTableWidget(len(names), len(headers))
        table.setHorizontalHeaderLabels(headers)
        if self.is_video:
            table.setColumnWidth(4, 133)
            self.resize(1060, 605)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(58)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.setColumnWidth(0, 65)
        table.setColumnWidth(1, 245)
        table.setColumnWidth(2, 112)
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        table.setTextElideMode(Qt.ElideMiddle)
        self.checks = []
        for i, name in enumerate(names):
            path = Path(name)
            info = str(destination(path)) if self.in_bin else (
                self.result_data.files[name][2] + "\n" + str(path.parent))
            checkbox = QCheckBox()
            checkbox.setAccessibleName(("选择 " if self.in_bin else "删除 ") + str(path))
            checkbox.setStyleSheet("padding-left:20px;")
            checkbox.toggled.connect(lambda checked, row=i: self.mark_row(row, checked))
            table.setCellWidget(i, 0, checkbox)
            self.checks.append(checkbox)
            for column, value in enumerate([path.name, size_text(self.stamps[name][0]), info], 1):
                item = QTableWidgetItem(value)
                item.setToolTip(str(path))
                table.setItem(i, column, item)
            if self.is_video:
                table.setItem(i, 4, QTableWidgetItem())
                self.paint_row(i, False)
        table.cellDoubleClicked.connect(lambda _, col: self.open_current() if col else None)
        layout.addWidget(table, 1)
        self.path = QLabel()
        self.path.setTextFormat(Qt.PlainText)
        self.path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.path.setWordWrap(True)
        self.path.setMinimumWidth(10)
        layout.addWidget(self.path)
        table.currentCellChanged.connect(self.show_path)
        table.setCurrentCell(0, 1)
        controls = QHBoxLayout()
        layout.addLayout(controls)

        def add(text, callback):
            button = QPushButton(text)
            button.setAutoDefault(False)
            button.clicked.connect(callback)
            controls.addWidget(button)
            return button

        add("打开文件", lambda: self.open_current())
        add("打开所在目录", lambda: self.open_current(True))
        controls.addStretch()
        self.summary = QLabel()
        controls.addWidget(self.summary)
        if self.in_bin:
            self.restore = add("还原所选", lambda: self.apply_action("restore"))
            self.remove = add("永久删除", lambda: self.apply_action("purge"))
        else:
            self.remove = add("删除所选", lambda: self.apply_action("recycle"))
        self.remove.setObjectName("danger")
        add("关闭", self.reject)
        self.update_selection()
        if batches:
            self.auto_select()

    def auto_select(self):
        self.suggestions = video_choices(self.batches, self.result_data)
        selected = set()
        for number, (keeper, _) in self.suggestions.items():
            if keeper:
                selected.update(p for p in self.batches[number] if p != keeper)
        self.set_checks(selected)
        skipped = sum(keeper is None for keeper, _ in self.suggestions.values())
        if len(self.batches) == 1:
            keeper, reason = next(iter(self.suggestions.values()))
            self.advice.setText(f"建议保留 · {reason}。勾选可调整。" if keeper else
                                f"{reason}，本组未自动勾选，请人工核对。")
            if keeper:
                self.table.setCurrentCell(self.names.index(keeper), 1)
        else:
            self.advice.setText(f"已预选 {len(self.batches)-skipped} 组，跳过 {skipped} 组。"
                                "悬停处理方式可查看依据，勾选可调整。")

    def clear_checks(self):
        self.suggestions.clear()
        self.set_checks(set())
        self.advice.setText("已清空勾选。可重新自动选择或手动勾选。")

    def set_checks(self, selected):
        for i, box in enumerate(self.checks):
            with QSignalBlocker(box):
                box.setChecked(self.names[i] in selected)
            self.paint_row(i, box.isChecked())
        self.update_selection()

    def show_path(self, row, *_):
        if row >= 0:
            self.path.setText(self.names[row])

    def open_current(self, folder=False):
        name = self.names[self.table.currentRow()]
        open_path(self, name, self.stamps[name], folder)

    def mark_row(self, row, checked):
        self.table.setCurrentCell(row, 1)
        self.paint_row(row, checked)
        self.update_selection()
        if self.suggestions:
            self.advice.setText("已手动调整。请按「处理方式」核对每组保留和待删除的文件。")

    def paint_row(self, row, checked):
        for column in (1, 2, 3):
            self.table.item(row, column).setForeground(QColor("#ad301e" if checked else "#203246"))
        if self.is_video:
            path = self.names[row]
            number = self.numbers[path]
            keeper, reason = self.suggestions.get(number, (None, ""))
            item = self.table.item(row, 4)
            state = "待删除" if checked else "保留"
            if keeper is None and reason and not checked:
                state = "保留待核对"
            item.setText(f"第 {number} 组 · {state}")
            item.setToolTip(reason if not keeper else f"{reason}，建议保留 {keeper}")
            item.setForeground(QColor("#ad301e" if checked else "#087e76"))

    def selection(self):
        return [p for p, box in zip(self.names, self.checks) if box.isChecked()]

    def update_selection(self):
        selected = self.selection()
        size = size_text(sum(self.stamps[p][0] for p in selected))
        marked = set(selected)
        all_selected = any(marked.issuperset(members) for members in self.batches.values())
        self.summary.setText("每组至少保留一份" if all_selected else
                             f"已选 {len(selected)} 份  ·  {size}")
        self.remove.setEnabled(bool(selected) and not all_selected)
        if self.in_bin:
            self.restore.setEnabled(bool(selected))

    def apply_action(self, action):
        selected = self.selection()
        allowed = {"restore", "purge"} if self.in_bin else {"recycle"}
        if not selected or action not in allowed:
            return
        count = len(selected)
        if action == "recycle":
            marked = set(selected)
            affected = {n: members for n, members in self.batches.items()
                        if not marked.isdisjoint(members)}
            if any(marked.issuperset(members) for members in affected.values()):
                QMessageBox.warning(self, "未删除任何文件", "每组至少保留一份。")
                return
            preview = []
            for n, members in affected.items():
                preview.append(f"第 {n} 组\n" + "\n".join(
                    f"【{'待删除' if p in marked else '保留'}】 {p}" for p in members))
            note = (f"将 {len(affected)} 组中标为「待删除」的 {count} 份文件移入原目录下的 "
                    ".SimilarFiles-Recycle。可从应用回收区还原，暂不释放磁盘空间。")
            if not confirm(self, "确认删除", note, preview, "移入回收区"):
                return
            try:
                for members in affected.values():
                    check_selection(members, marked.intersection(members), self.stamps)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "未删除任何文件", str(exc))
                return
        elif action == "purge":
            note = f"永久删除下列 {count} 份文件？此操作不经过系统回收站，无法撤销。"
            if not confirm(self, "确认永久删除", note, selected, "确认永久删除"):
                return

        errors = []
        for name in selected:
            try:
                if action == "recycle":
                    target = recycle(name, self.stamps[name])
                    self.result_data.removed[name] = target
                    self.changed = True
                    self.result_data.recycled[target] = stamp(Path(target))
                else:
                    original = process_bin(name, self.stamps[name], permanent=action == "purge")
                    self.changed = True
                    del self.result_data.recycled[name]
                    if action == "restore":
                        self.restored = True
                        if self.result_data.removed.get(original) == name:
                            self.result_data.stamps[original] = stamp(Path(original))
                            del self.result_data.removed[original]
            except (OSError, ValueError) as exc:
                errors.append(f"{name}\n{exc}")
        if errors:
            QMessageBox.warning(self, "部分操作未完成，请核对文件位置", "\n\n".join(errors))
        if self.changed:
            self.accept()
