import csv
import os
from pathlib import Path
import sys
import time

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QThread, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QDialog, QFileDialog, QFrame,
    QHBoxLayout, QHeaderView, QLabel, QListWidget, QMainWindow, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QStackedWidget,
    QTableView, QVBoxLayout, QWidget,
)

# One BLAS thread per matrix keeps parallel comparisons from oversubscribing.
os.environ["OPENBLAS_NUM_THREADS"] = "1"

from hardware import devices
from review import groups, remaining_pairs
from review_ui import ReviewDialog, open_path, size_text
from scanner import Cancelled, Results, TEXT, VIDEO, scan


TITLE = "相似文件查找  2.2"
STYLE = """
QWidget {font: 10pt "Microsoft YaHei UI"; color:#203246;}
QMainWindow, QDialog {background:#f2f5f8;}
QFrame#card {background:white; border:1px solid #dae2eb; border-radius:12px;}
QLabel#title {font-size:20pt; font-weight:700; color:#14283e;}
QLabel#section {font-size:12pt; font-weight:650;}
QLabel#muted {color:#576c81; font-size:9pt;}
QLabel#badge {background:#daf3ec; color:#116954; padding:5px 12px; border-radius:10px;}
QPushButton, QSpinBox {border:1px solid #c9d6df; background:white;
 border-radius:6px; padding:6px 12px; font-weight:500;}
QPushButton:hover {background:#eef8f7; border-color:#4ca99c;}
QPushButton:pressed {background:#d6eae9;}
QPushButton#primary {background:#087e76; border:none; color:white; padding:11px; font-weight:650;}
QPushButton#primary:hover {background:#066860;}
QPushButton#danger:enabled {color:#b63627; background:#fff3ee; border-color:#efb8b1;}
QPushButton#danger:hover:enabled {background:#ffe5dd;}
QPushButton:disabled, QPushButton#primary:disabled {background:#ecf0f3; color:#8292a3; border-color:#e1e6eb;}
QCheckBox {spacing:8px; padding:3px;}
QListWidget, QTableView, QPlainTextEdit {background:#fbfcfe; border:1px solid #e0e6ee;
 border-radius:6px; selection-background-color:#d6f1ed; selection-color:#103a38; outline:none;}
QTableView {background:white; alternate-background-color:#f6f9fc;}
QListWidget::item {padding:6px 2px;}
QHeaderView::section {background:#f0f4f8; padding:9px 5px; border:none; color:#53667b; font-weight:600;}
QProgressBar {background:#e2e8ef; border:none; border-radius:3px; height:6px;}
QProgressBar::chunk {background:#099d8f; border-radius:3px;}
"""


def icon():
    pix = QPixmap(96, 96)
    pix.fill(Qt.transparent)
    paint = QPainter(pix)
    paint.setRenderHint(QPainter.Antialiasing)
    paint.setBrush(QColor("#087e76"))
    paint.setPen(Qt.NoPen)
    paint.drawRoundedRect(1, 1, 94, 94, 24, 24)
    paint.setBrush(Qt.NoBrush)
    paint.setPen(QPen(QColor("#a3e6dc"), 5))
    paint.drawRoundedRect(21, 21, 38, 48, 5, 5)
    paint.setBrush(QColor("#087e76"))
    paint.setPen(QPen(QColor("white"), 5))
    paint.drawRoundedRect(36, 31, 38, 47, 5, 5)
    paint.drawLine(45, 48, 64, 48)
    paint.drawLine(45, 59, 59, 59)
    paint.end()
    return QIcon(pix)


def label(text, style="muted"):
    widget = QLabel(text)
    widget.setTextFormat(Qt.PlainText)
    widget.setObjectName(style)
    return widget


def button(text, action):
    widget = QPushButton(text)
    widget.clicked.connect(action)
    return widget


def row(*widgets):
    layout = QHBoxLayout()
    for widget in widgets:
        if widget is None:
            layout.addStretch()
        else:
            layout.addWidget(widget)
    return layout


def card(parent, stretch=0):
    frame = QFrame()
    frame.setObjectName("card")
    parent.addWidget(frame, stretch)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(19, 19, 19, 19)
    layout.setSpacing(12)
    return layout


class Worker(QThread):
    progress = Signal(int, int, str)

    def __init__(self, *args, **options):
        super().__init__()
        self.args = args
        self.options = options
        self.result = None
        self.failure = None
        self.last = 0

    def check(self):
        if self.isInterruptionRequested():
            raise Cancelled()

    def update(self, n, total, name):
        now = time.monotonic()
        if not total or now - self.last > 0.1:
            self.progress.emit(n, total, name)
            self.last = now

    def run(self):
        try:
            self.result = scan(*self.args, self.check, self.update, **self.options)
        except Cancelled:
            pass
        except Exception as exc:
            self.failure = str(exc) or type(exc).__name__


class Pairs(QAbstractTableModel):
    headers = ("组", "匹配类型", "相似度", "文件 A", "文件 B")

    def __init__(self, result):
        super().__init__()
        self.result = result
        self.numbers, self.groups = groups(result.pairs)
        result.pairs.sort(key=lambda pair: self.numbers[pair[0]])

    def rowCount(self, parent=QModelIndex()):
        return len(self.result.pairs)

    def columnCount(self, parent=QModelIndex()):
        return len(self.headers)

    def headerData(self, index, orientation, role):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.headers[index]

    def data(self, index, role):
        a, b, reason, score, detail = self.result.pairs[index.row()]
        col = index.column()
        if role == Qt.DisplayRole:
            return (str(self.numbers[a]), reason, f"{score:.1%}", Path(a).name, Path(b).name)[col]
        if role == Qt.ToolTipRole:
            return (f"第 {self.numbers[a]} 组", detail, detail, a, b)[col]
        if role == Qt.ForegroundRole and col == 2:
            return QColor("#08796f")
        if role == Qt.TextAlignmentRole and col < 3:
            return Qt.AlignCenter


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(TITLE)
        self.setWindowIcon(icon())
        self.resize(1120, 735)
        self.setMinimumSize(960, 645)
        self.setAcceptDrops(True)
        self.worker = None
        self.result = Results()
        self.closing = False
        self.database = Path(os.getenv("LOCALAPPDATA", Path.home())) / "SimilarFiles" / "features-v2.db"

        body = QWidget()
        self.setCentralWidget(body)
        page = QVBoxLayout(body)
        page.setContentsMargins(24, 20, 24, 15)
        page.setSpacing(16)
        logo = QLabel()
        logo.setPixmap(self.windowIcon().pixmap(43, 43))
        page.addLayout(row(logo, label(TITLE, "title"), None, label("离线运行   ·   手动清理", "badge")))
        content = QHBoxLayout()
        content.setSpacing(16)
        page.addLayout(content, 1)
        left = card(content)
        left.parentWidget().setFixedWidth(285)
        self.add = button("添加文件夹", self.choose)
        self.remove = button("移出", self.remove_root)
        self.remove.setEnabled(False)
        self.remove.setToolTip("仅从本次扫描范围移出")
        left.addWidget(label("扫描范围", "section"))
        left.addLayout(row(self.add, self.remove))
        self.roots = QListWidget()
        self.roots.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.roots.setTextElideMode(Qt.ElideMiddle)
        self.roots.currentRowChanged.connect(lambda i: self.remove.setEnabled(i >= 0))
        left.addWidget(self.roots, 1)
        left.addWidget(label("可拖入多个文件夹，包含子目录"))
        left.addSpacing(6)
        left.addWidget(label("检测选项", "section"))
        self.text = QCheckBox("文本")
        self.video = QCheckBox("视频")
        self.hw = QCheckBox("优先使用硬件解码")
        for control in (self.text, self.video, self.hw):
            control.setChecked(True)
        self.text.setToolTip("、".join(sorted(TEXT)))
        self.video.setToolTip("、".join(sorted(VIDEO)))
        self.hw.setToolTip("自动尝试 D3D11VA，失败后回退 CPU。已缓存的视频复用原指纹。")
        self.video.toggled.connect(self.hw.setEnabled)
        self.parallel = QSpinBox()
        self.parallel.setRange(0, 8)
        self.parallel.setSpecialValueText("自动")
        self.parallel.setToolTip("自动按 CPU 与可用内存设置，网络盘最多 3 路。可手动选择 1–8 路。")
        self.strict = QCheckBox("完整校验所有视频")
        self.strict.setToolTip("默认大视频按大小初筛，再用修改时间和五段采样复用指纹。"
                               "勾选后每次都完整读取，检查未更新修改时间的局部改动。")
        self.threshold = QSpinBox()
        self.threshold.setRange(60, 100)
        self.threshold.setSuffix(" %")
        self.threshold.setValue(80)
        left.addLayout(row(self.text, self.video, None))
        left.addWidget(self.hw)
        left.addWidget(self.strict)
        self.video.toggled.connect(self.strict.setEnabled)
        left.addLayout(row(QLabel("并行文件数"), None, self.parallel))
        left.addLayout(row(QLabel("最低相似度"), None, self.threshold))
        self.threshold.setToolTip("调低阈值可找出更多候选，需人工核对")
        self.start = button("开始扫描", self.run_scan)
        self.start.setShortcut("F5")
        self.start.setObjectName("primary")
        self.start.setToolTip("F5")
        left.addWidget(self.start)
        right = card(content, 1)
        self.heading = label("扫描结果", "section")
        self.export = button("导出 CSV", self.export_csv)
        self.export.setEnabled(False)
        self.errors = button("查看异常", self.show_errors)
        self.errors.hide()
        self.bin_button = button("回收区", self.open_bin)
        self.bin_button.setEnabled(False)
        self.bin_button.setToolTip("扫描原目录后可还原文件或永久删除所选项")
        right.addLayout(row(self.heading, None, self.errors, self.bin_button, self.export))
        self.status = label("准备就绪")
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        right.addWidget(self.status)
        right.addWidget(self.bar)
        self.stack = QStackedWidget()
        self.message = label("将文件夹拖到窗口，或点击左侧「添加文件夹」\n\n可跨文件夹查找相同内容、近似文本和相似画面", "empty")
        self.message.setAlignment(Qt.AlignCenter)
        self.message.setWordWrap(True)
        self.message.setMinimumWidth(10)
        self.stack.addWidget(self.message)
        self.table = QTableView()
        self.table.doubleClicked.connect(self.open_cell)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.stack.addWidget(self.table)
        right.addWidget(self.stack, 1)
        self.detail = label("")
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.detail.hide()
        self.batch = button("视频自动选择", self.review_videos)
        self.batch.setToolTip("预览所有视频组的保留建议，可修改勾选后统一确认")
        self.manage = button("管理本组", self.review_group)
        self.manage.setObjectName("primary")
        self.manage.setToolTip("查看本组所有文件，勾选并确认删除")
        detail_row = row(self.detail, self.batch, self.manage)
        detail_row.setStretch(0, 1)
        right.addLayout(detail_row)
        self.paths = []
        for i in range(2):
            line = label("")
            line.setMinimumWidth(10)
            line.setTextInteractionFlags(Qt.TextSelectableByMouse)
            open_file = button("打开文件", lambda _, index=i: self.open_member(index))
            open_dir = button("所在目录", lambda _, index=i: self.open_member(index, True))
            folder_row = row(line, open_file, open_dir)
            folder_row.setStretch(0, 1)
            right.addLayout(folder_row)
            self.paths.append((line, open_file, open_dir))
        self.show_details()
        hardware = label(devices())
        hardware.setToolTip(hardware.text())
        hardware.setWordWrap(True)
        page.addWidget(hardware)

    def dragEnterEvent(self, event):
        if not self.worker and event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        if self.worker:
            return
        for url in event.mimeData().urls():
            if url.isLocalFile():
                self.add_root(url.toLocalFile())
        event.acceptProposedAction()

    def choose(self):
        folder = QFileDialog.getExistingDirectory(self, "选择扫描文件夹")
        if folder:
            self.add_root(folder)

    def add_root(self, value):
        path = Path(value).absolute()
        if path.is_dir() and path not in self.folders():
            self.roots.addItem(str(path))
            item = self.roots.item(self.roots.count() - 1)
            item.setToolTip(str(path))
            self.roots.setCurrentItem(item)

    def folders(self):
        return [Path(self.roots.item(i).text()) for i in range(self.roots.count())]

    def remove_root(self):
        self.roots.takeItem(self.roots.currentRow())

    def run_scan(self):
        if self.worker:
            self.worker.requestInterruption()
            self.start.setEnabled(False)
            self.start.setText("正在停止…")
            return
        kinds = [c.text() for c in (self.text, self.video) if c.isChecked()]
        if not self.roots.count() or not kinds:
            QMessageBox.information(self, TITLE, "请添加文件夹，并勾选至少一种文件类型。")
            return
        self.setWindowTitle(f"{TITLE} · 扫描中")
        self.table.setModel(None)
        self.model = None
        self.result = Results()
        self.switch_controls(False)
        self.export.setEnabled(False)
        self.bin_button.setEnabled(False)
        self.errors.hide()
        self.heading.setText("扫描结果")
        self.stack.setCurrentIndex(0)
        self.message.setText("正在建立指纹并比对内容…\n\n可以随时停止，已保存的指纹会在下次扫描时复用。")
        self.show_details()
        self.worker = Worker(self.folders(), kinds, self.threshold.value() / 100,
                             self.hw.isChecked(), self.database,
                             workers=self.parallel.value(), strict=self.strict.isChecked())
        self.worker.progress.connect(self.progress)
        self.worker.finished.connect(self.finished)
        self.worker.start()

    def switch_controls(self, on):
        for control in (self.add, self.roots, self.text, self.video, self.threshold, self.parallel):
            control.setEnabled(on)
        self.remove.setEnabled(on and self.roots.currentRow() >= 0)
        self.hw.setEnabled(on and self.video.isChecked())
        self.strict.setEnabled(on and self.video.isChecked())
        self.start.setEnabled(True)
        self.start.setText("开始扫描" if on else "停止扫描")

    def progress(self, n, total, name):
        self.bar.setRange(0, total)
        self.bar.setValue(n)
        header, _, activity = name.partition("\n")
        text = f"{n} / {total}    {header}" if total else header
        self.status.setText(self.status.fontMetrics().elidedText(text, Qt.ElideMiddle, self.status.width()))
        metrics = self.message.fontMetrics()
        lines = [metrics.elidedText(line, Qt.ElideMiddle, self.stack.width() - 24)
                 for line in activity.splitlines()]
        self.message.setText("\n\n".join(lines) if lines else header)

    def finished(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        if self.closing:
            self.close()
            return
        self.switch_controls(True)
        self.bar.setRange(0, 1)
        self.bar.setValue(int(worker.result is not None))
        if worker.result is None:
            self.status.setText("扫描失败" if worker.failure else "已停止")
            self.message.setText(worker.failure or "本次扫描已停止。可调整范围后重新开始。")
            self.setWindowTitle(TITLE)
            return
        self.result = worker.result
        self.original_pairs = self.result.pairs
        self.refresh_results()

    def refresh_results(self, row_index=0):
        self.result.pairs = remaining_pairs(self.original_pairs, self.result.removed)
        self.model = Pairs(self.result)
        self.video_groups = {n: members for n, members in enumerate(self.model.groups, 1)
                             if self.result.files[members[0]][0] == "视频"}
        count = len(self.result.pairs)
        errors = len(self.result.errors)
        recycled = len(self.result.recycled)
        self.heading.setText(f"扫描结果   ·   {len(self.model.groups)} 组   {count:,} 对")
        self.setWindowTitle(f"{TITLE} · {count} 对匹配 · {errors} 项异常")
        self.status.setText(f"已检查 {len(self.result.files):,} 个文件    /    复用 {self.result.hits:,} 份指纹    /    用时 {self.result.elapsed:.1f} 秒")
        self.bin_button.setText(f"回收区 ({recycled})")
        self.bin_button.setEnabled(bool(recycled))
        self.errors.setVisible(bool(errors))
        self.errors.setText(f"{errors} 项异常")
        self.export.setEnabled(bool(count))
        self.table.setModel(self.model)
        self.table.selectionModel().currentRowChanged.connect(self.show_details)
        for col, width in enumerate((46, 156, 74)):
            self.table.setColumnWidth(col, width)
        for col in (3, 4):
            self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.Stretch)
        if count:
            self.stack.setCurrentIndex(1)
            self.table.selectRow(min(max(0, row_index), count - 1))
        else:
            self.show_details()
            self.stack.setCurrentIndex(0)
            if recycled:
                self.message.setText("当前没有匹配对。点击「回收区」可还原文件或永久删除。")
            else:
                self.message.setText("没有找到符合条件的文件对。" if self.result.files else
                                     "没有读到支持的文件。请检查目录权限和文件类型。")

    def show_details(self, index=QModelIndex()):
        active = index.isValid()
        self.detail.setVisible(active)
        self.manage.setVisible(active)
        self.batch.setVisible(active and bool(self.video_groups))
        if active:
            pair = self.result.pairs[index.row()]
            number = self.model.numbers[pair[0]]
            self.manage.setText(f"管理第 {number} 组 · {len(self.model.groups[number-1])} 份文件")
            self.detail.setText(pair[4])
        for i, (line, open_file, open_dir) in enumerate(self.paths):
            for widget in (line, open_file, open_dir):
                widget.setVisible(active)
            if active:
                path = pair[i]
                _, size, info = self.result.files[path]
                short = line.fontMetrics().elidedText(path, Qt.ElideMiddle, self.stack.width() - 230)
                line.setText(f"{'AB'[i]}   {short}\n      {size_text(size)}   ·   {info}")
                line.setToolTip(path)

    def open_member(self, index, folder=False):
        current = self.table.currentIndex()
        if current.isValid():
            name = self.result.pairs[current.row()][index]
            open_path(self, name, self.result.stamps[name], folder)

    def open_cell(self, index):
        if index.column() in (3, 4):
            self.open_member(index.column() - 3)
        else:
            self.review_group()

    def review_group(self):
        current = self.table.currentIndex()
        if not current.isValid():
            return
        number = self.model.numbers[self.result.pairs[current.row()][0]]
        dialog = ReviewDialog(self, self.model.groups[number - 1], number)
        if dialog.exec():
            self.refresh_results(current.row())
            self.status.setText("已移入应用回收区。可点击「回收区」还原，或永久删除以释放空间。")

    def review_videos(self):
        if not self.video_groups:
            return
        names = [name for members in self.video_groups.values() for name in members]
        dialog = ReviewDialog(self, names, batches=self.video_groups)
        if dialog.exec():
            self.refresh_results(self.table.currentIndex().row())
            self.status.setText("已移入应用回收区。可点击「回收区」还原，或永久删除以释放空间。")

    def open_bin(self):
        names = sorted(self.result.recycled, key=lambda p: Path(p).parent.name, reverse=True)
        if not names:
            return
        current = self.table.currentIndex().row()
        dialog = ReviewDialog(self, names)
        if dialog.exec():
            self.refresh_results(current)
            if dialog.restored:
                self.status.setText("已还原。若文件来自之前的扫描，请重新扫描以更新匹配结果。")
            else:
                self.status.setText("已永久删除回收区中选定的文件。")

    def show_errors(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("未能完整检查的文件或目录")
        dialog.resize(720, 390)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText("\n\n".join(self.result.errors))
        layout.addWidget(text)
        dialog.exec()

    def export_csv(self):
        target, _ = QFileDialog.getSaveFileName(self, "导出扫描结果", "相似文件.csv", "CSV (*.csv)")
        if not target:
            return
        try:
            with open(target, "x", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["文件 A", "文件 B", "匹配类型", "相似度", "依据"])
                for a, b, reason, score, detail in self.result.pairs:
                    writer.writerow([a, b, reason, f"{score:.1%}", detail])
        except FileExistsError:
            QMessageBox.warning(self, TITLE, "目标文件已存在，请使用新文件名。")
        except OSError as exc:
            QMessageBox.warning(self, TITLE, str(exc))

    def closeEvent(self, event):
        if self.worker:
            self.closing = True
            self.worker.requestInterruption()
            event.ignore()
        else:
            event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    window = Window()
    for folder in sys.argv[1:]:
        window.add_root(folder)
    window.show()
    sys.exit(app.exec())
