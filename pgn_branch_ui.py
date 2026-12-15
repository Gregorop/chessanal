"""
pgn_branch_analyzer.py — PGN Branch Analyzer (UI).

Требования:
    pip install PyQt5 python-chess
Положите stockfish.exe (Windows) или stockfish (Linux/macOS) рядом с файлами.
Запуск:
    python pgn_branch_analyzer.py
"""
import os
import sys
import csv

import chess

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QFileDialog, QTableWidget, QTableWidgetItem,
    QTabWidget, QTextEdit, QLineEdit, QSpinBox, QComboBox,
    QMessageBox, QProgressBar, QHeaderView, QGroupBox, QCheckBox,
)

from pgn_core import (
    PositionGraph, EvaluationSequenceWorker, ChessBoardWidget, find_stockfish,
)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("PGN Branch Analyzer — анализ дебютной базы")
        self.resize(1340, 880)

        self.graph = PositionGraph()
        self.branch_items = []
        self.search_results = []
        self.reverse_results = []
        self.move_dictionary_items = []
        self.worker = None
        self.engine_path = find_stockfish()
        self.player_color = chess.WHITE

        self._build_ui()
        self._set_status("Загрузите PGN-файлы для построения графа позиций.")

    # ------------------------------------------------------------------ #
    #  Построение UI
    # ------------------------------------------------------------------ #
    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)

        # ---------- Верхняя панель ----------
        top = QHBoxLayout()
        self.load_btn = QPushButton("Загрузить PGN")
        self.load_btn.clicked.connect(self.load_pgn)
        self.analyze_btn = QPushButton("Анализ веток")
        self.analyze_btn.clicked.connect(self.analyze_branches)
        self.analyze_btn.setEnabled(False)
        top.addWidget(self.load_btn)
        top.addWidget(self.analyze_btn)

        top.addSpacing(16)
        top.addWidget(QLabel("Моя сторона:"))
        self.color_combo = QComboBox()
        self.color_combo.addItem("Белые", chess.WHITE)
        self.color_combo.addItem("Чёрные", chess.BLACK)
        self.color_combo.currentIndexChanged.connect(self.on_color_changed)
        top.addWidget(self.color_combo)

        top.addSpacing(20)
        top.addWidget(QLabel("Stockfish:"))
        self.engine_label = QLabel(
            os.path.basename(self.engine_path) if self.engine_path else "не найден")
        self.engine_label.setStyleSheet(
            "color: #16803c;" if self.engine_path else "color: #b45309;")
        top.addWidget(self.engine_label)
        self.engine_btn = QPushButton("Выбрать движок…")
        self.engine_btn.clicked.connect(self.choose_engine)
        top.addWidget(self.engine_btn)
        top.addStretch()
        self.stats_label = QLabel("Партии: 0 | Позиций: 0")
        top.addWidget(self.stats_label)
        layout.addLayout(top)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)

        # ================= Вкладка: Объединение веток =================
        branch_tab = QWidget()
        branch_layout = QVBoxLayout(branch_tab)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel(
            "Предлагаются изменения только на ваших ходах; "
            "ходы соперника берутся из PGN."))
        filter_row.addStretch()
        filter_row.addWidget(QLabel("Мин. частота позиции:"))
        self.freq_spin = QSpinBox()
        self.freq_spin.setRange(1, 100)
        self.freq_spin.setValue(1)
        filter_row.addWidget(self.freq_spin)
        self.merge_only_cb = QCheckBox("Только слияния")
        filter_row.addWidget(self.merge_only_cb)
        self.export_btn = QPushButton("Экспорт CSV")
        self.export_btn.clicked.connect(self.export_branches)
        filter_row.addWidget(self.export_btn)
        branch_layout.addLayout(filter_row)

        self.branch_table = QTableWidget(0, 7)
        self.branch_table.setHorizontalHeaderLabels(
            ["Тип", "Позиция (FEN)", "Ветка из базы", "Предложенный ход",
             "Существующая ветка после слияния", "Выигрыш", "Комментарий"])
        self.branch_table.horizontalHeader().setSectionResizeMode(6, QHeaderView.Stretch)
        self.branch_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.branch_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.branch_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.branch_table.itemSelectionChanged.connect(self.show_branch_detail)
        branch_layout.addWidget(self.branch_table)

        self.branch_detail = QTextEdit()
        self.branch_detail.setReadOnly(True)
        self.branch_detail.setMaximumHeight(110)
        branch_layout.addWidget(self.branch_detail)
        self.branch_board = ChessBoardWidget("Позиция из FEN", self.player_color)
        self.branch_board.setMaximumHeight(300)
        branch_layout.addWidget(self.branch_board)
        self.tabs.addTab(branch_tab, "Объединение веток")

        # ================= Вкладка: Поиск по FEN (база → цель) =================
        fen_tab = QWidget()
        fen_layout = QVBoxLayout(fen_tab)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Целевая FEN:"))
        self.fen_input = QLineEdit()
        self.fen_input.setPlaceholderText(
            "Например: rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1")
        controls.addWidget(self.fen_input, 1)
        controls.addWidget(QLabel("Макс. полуходов:"))
        self.depth_spin = QSpinBox()
        self.depth_spin.setRange(1, 6)
        self.depth_spin.setValue(4)
        controls.addWidget(self.depth_spin)
        self.search_btn = QPushButton("Найти пути")
        self.search_btn.clicked.connect(self.search_fen)
        self.search_btn.setEnabled(False)
        controls.addWidget(self.search_btn)
        fen_layout.addLayout(controls)

        self.result_table = QTableWidget(0, 6)
        self.result_table.setHorizontalHeaderLabels(
            ["Полуходов", "Позиция в базе / путь до неё", "Ходы к цели",
             "Первый ход", "Чей ход", "Тип первого хода"])
        self.result_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.result_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.result_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.result_table.itemSelectionChanged.connect(self.show_search_detail)
        fen_layout.addWidget(self.result_table)

        boards_row = QHBoxLayout()
        self.start_board = ChessBoardWidget("Позиция FEN (откуда)", self.player_color)
        self.target_board = ChessBoardWidget("Целевая позиция", self.player_color)
        boards_row.addWidget(self.start_board, 1)
        boards_row.addWidget(self.target_board, 1)
        fen_layout.addLayout(boards_row)

        engine_box = QGroupBox("Оценка Stockfish для выбранного пути")
        eb = QHBoxLayout(engine_box)
        eb.addWidget(QLabel("Глубина:"))
        self.sf_depth = QSpinBox()
        self.sf_depth.setRange(8, 40)
        self.sf_depth.setValue(18)
        eb.addWidget(self.sf_depth)
        self.eval_btn = QPushButton("Оценить позицию и первый ход")
        self.eval_btn.clicked.connect(self.evaluate_selected)
        self.eval_btn.setEnabled(False)
        eb.addWidget(self.eval_btn)
        eb.addStretch()
        fen_layout.addWidget(engine_box)

        self.eval_output = QTextEdit()
        self.eval_output.setReadOnly(True)
        self.eval_output.setMaximumHeight(170)
        fen_layout.addWidget(self.eval_output)
        self.tabs.addTab(fen_tab, "Поиск по FEN")

        # ================= Вкладка: Из FEN в базу (обратный поиск) =================
        rev_tab = QWidget()
        rev_layout = QVBoxLayout(rev_tab)

        rev_controls = QHBoxLayout()
        rev_controls.addWidget(QLabel("Стартовая FEN:"))
        self.rev_fen_input = QLineEdit()
        self.rev_fen_input.setPlaceholderText(
            "Позиция, из которой ищем попадание в базу")
        rev_controls.addWidget(self.rev_fen_input, 1)
        rev_controls.addWidget(QLabel("Макс. полуходов:"))
        self.rev_depth_spin = QSpinBox()
        self.rev_depth_spin.setRange(1, 6)
        self.rev_depth_spin.setValue(4)
        rev_controls.addWidget(self.rev_depth_spin)
        self.rev_only_cont_cb = QCheckBox("Только с продолжением")
        rev_controls.addWidget(self.rev_only_cont_cb)
        self.rev_search_btn = QPushButton("Найти попадания")
        self.rev_search_btn.clicked.connect(self.reverse_search)
        self.rev_search_btn.setEnabled(False)
        rev_controls.addWidget(self.rev_search_btn)
        rev_layout.addLayout(rev_controls)

        rev_layout.addWidget(QLabel(
            "Перебор ходов из указанной позиции. На обеих сторонах разрешены "
            "все легальные ходы. Результат — позиции базы, в которые можно "
            "попасть за N полуходов. Помните: число узлов растёт как ~30^N."))

        self.rev_table = QTableWidget(0, 7)
        self.rev_table.setHorizontalHeaderLabels(
            ["Полуходов", "Ходы из стартовой FEN", "Первая позиция базы (FEN)",
             "Путь в базе до неё", "Первый ход", "Продолжений", "Частота"])
        self.rev_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.rev_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.rev_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.rev_table.itemSelectionChanged.connect(self.show_reverse_detail)
        rev_layout.addWidget(self.rev_table)

        rev_boards = QHBoxLayout()
        self.rev_start_board = ChessBoardWidget("Стартовая FEN", self.player_color)
        self.rev_hit_board = ChessBoardWidget("Позиция базы (попадание)", self.player_color)
        rev_boards.addWidget(self.rev_start_board, 1)
        rev_boards.addWidget(self.rev_hit_board, 1)
        rev_layout.addLayout(rev_boards)

        self.rev_detail = QTextEdit()
        self.rev_detail.setReadOnly(True)
        self.rev_detail.setMaximumHeight(130)
        rev_layout.addWidget(self.rev_detail)

        self.tabs.addTab(rev_tab, "Из FEN в базу")

        # ================= Вкладка: Словарь ходов из PGN =================
        moves_tab = QWidget()
        moves_layout = QVBoxLayout(moves_tab)
        moves_controls = QHBoxLayout()
        moves_controls.addWidget(QLabel("Фигура:"))
        self.move_piece_combo = QComboBox()
        self._populate_move_piece_combo()
        self.move_piece_combo.currentIndexChanged.connect(self.refresh_move_dictionary)
        moves_controls.addWidget(self.move_piece_combo)
        moves_controls.addWidget(QLabel("Поле отправления:"))
        self.move_from_combo = QComboBox()
        self.move_from_combo.addItem("Все поля", "")
        self.move_from_combo.currentIndexChanged.connect(
            lambda: self.refresh_move_dictionary(update_sources=False))
        moves_controls.addWidget(self.move_from_combo)
        self.move_count_label = QLabel("Ходов: 0")
        moves_controls.addStretch()
        moves_controls.addWidget(self.move_count_label)
        moves_layout.addLayout(moves_controls)

        moves_split = QHBoxLayout()
        self.move_table = QTableWidget(0, 5)
        self.move_table.setHorizontalHeaderLabels(
            ["Фигура", "Откуда", "Куда", "Ход (SAN)", "Частота"])
        self.move_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.move_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.move_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.move_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.move_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.move_table.setSelectionMode(QTableWidget.SingleSelection)
        self.move_table.setSortingEnabled(False)
        self.move_table.itemSelectionChanged.connect(self.show_move_detail)
        moves_split.addWidget(self.move_table, 3)

        move_right = QVBoxLayout()
        self.move_board = ChessBoardWidget("Позиция до выбранного хода", self.player_color)
        self.move_board.setMinimumHeight(340)
        move_right.addWidget(self.move_board, 1)
        self.move_detail = QTextEdit()
        self.move_detail.setReadOnly(True)
        self.move_detail.setMaximumHeight(125)
        move_right.addWidget(self.move_detail)
        moves_split.addLayout(move_right, 2)
        moves_layout.addLayout(moves_split)
        moves_note = QLabel(
            "Строка объединяет одинаковые ходы одной и той же фигурой "
            "(с учётом поля отправления и назначения). Выберите строку — "
            "на доске появится пример позиции до хода и стрелка.")
        moves_note.setWordWrap(True)
        moves_layout.addWidget(moves_note)
        self.tabs.addTab(moves_tab, "Словарь ходов")

        # ---------- Статус ----------
        self.progress = QProgressBar()
        self.progress.setMaximumHeight(12)
        self.progress.setRange(0, 1)
        layout.addWidget(self.progress)
        self.status = QLabel()
        layout.addWidget(self.status)

    def _set_status(self, text):
        self.status.setText(text)

    # ------------------------------------------------------------------ #
    #  Сторона / ориентация
    # ------------------------------------------------------------------ #
    def _populate_move_piece_combo(self):
        """В словаре показываем только фигуры выбранной стороны игрока."""
        if not hasattr(self, "move_piece_combo"):
            return
        piece_names = (
            [("K", "Король ♔"), ("Q", "Ферзь ♕"), ("R", "Ладья ♖"),
             ("B", "Слон ♗"), ("N", "Конь ♘"), ("P", "Пешка ♙")]
            if self.player_color == chess.WHITE else
            [("k", "Король ♚"), ("q", "Ферзь ♛"), ("r", "Ладья ♜"),
             ("b", "Слон ♝"), ("n", "Конь ♞"), ("p", "Пешка ♟")]
        )
        previous = self.move_piece_combo.currentData()
        self.move_piece_combo.blockSignals(True)
        self.move_piece_combo.clear()
        self.move_piece_combo.addItem("Все фигуры моей стороны", "")
        for symbol, name in piece_names:
            self.move_piece_combo.addItem(name, symbol)
        idx = self.move_piece_combo.findData(previous)
        self.move_piece_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.move_piece_combo.blockSignals(False)

    def on_color_changed(self):
        self.player_color = self.color_combo.currentData()
        self._populate_move_piece_combo()
        self.refresh_move_dictionary()
        for board in (self.branch_board, self.start_board, self.target_board,
                      self.rev_start_board, self.rev_hit_board, self.move_board):
            board.set_orientation(self.player_color)

        self.search_results = []
        self.result_table.setRowCount(0)
        self.eval_output.clear()
        self.eval_btn.setEnabled(False)

        self.reverse_results = []
        self.rev_table.setRowCount(0)
        self.rev_detail.clear()
        self.rev_hit_board.clear_position()

        if self.graph.positions_seen:
            self._set_status(
                "Сторона изменена. Перезапустите «Анализ веток», «Найти пути» "
                "или «Найти попадания».")
        else:
            self._set_status("Сторона изменена. Загрузите PGN-файлы.")

    # ------------------------------------------------------------------ #
    #  Загрузка
    # ------------------------------------------------------------------ #
    def load_pgn(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Выберите PGN-файлы", "", "PGN files (*.pgn);;All files (*.*)")
        if not files:
            return
        self.progress.setRange(0, 0)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            errors = self.graph.load_files(files)
        finally:
            QApplication.restoreOverrideCursor()
            self.progress.setRange(0, 1)
        self.stats_label.setText(
            f"Партии: {self.graph.game_count} | Позиций: {self.graph.positions_seen} | "
            f"Переходов: {sum(len(v) for v in self.graph.edges.values())}")
        enabled = self.graph.positions_seen > 0
        self.analyze_btn.setEnabled(enabled)
        self.search_btn.setEnabled(enabled)
        self.rev_search_btn.setEnabled(enabled)
        self.refresh_move_dictionary()

        message = (f"Загружено файлов: {len(files)}. {self.graph.game_count} партий, "
                   f"{self.graph.positions_seen} уникальных позиций.")
        if errors:
            message += "\n\nПредупреждения:\n" + "\n".join(errors[:12])
        QMessageBox.information(self, "Загрузка PGN", message)
        self._set_status("Граф позиций построен в памяти.")

    def refresh_move_dictionary(self, update_sources=True):
        if not hasattr(self, "move_table"):
            return
        symbol = self.move_piece_combo.currentData()
        if update_sources:
            previous_from = self.move_from_combo.currentData()
            source_items = [
                item for item in self.graph.get_move_dictionary(symbol)
                if item["piece"].isupper() == (self.player_color == chess.WHITE)
            ]
            sources = sorted({item["from"] for item in source_items})
            self.move_from_combo.blockSignals(True)
            self.move_from_combo.clear()
            self.move_from_combo.addItem("Все поля", "")
            for square in sources:
                self.move_from_combo.addItem(square.upper(), square)
            idx = self.move_from_combo.findData(previous_from)
            self.move_from_combo.setCurrentIndex(idx if idx >= 0 else 0)
            self.move_from_combo.blockSignals(False)
        from_square = self.move_from_combo.currentData()
        # Учитываем настройку «Моя сторона»: в словаре анализируются только
        # ходы фигур игрока, а не всегда белых и не ходы обеих сторон сразу.
        self.move_dictionary_items = [
            item for item in self.graph.get_move_dictionary(symbol)
            if (item["piece"].isupper() == (self.player_color == chess.WHITE))
            and (not from_square or item["from"] == from_square)
        ]
        # При выборе конкретного поля оставляем только пункт назначения и частоту.
        compact = bool(from_square)
        self.move_table.setColumnHidden(0, compact)
        self.move_table.setColumnHidden(1, compact)
        self.move_table.setColumnHidden(3, compact)
        self.move_table.setHorizontalHeaderLabels(
            ["Фигура", "Откуда", "Куда", "Ход (SAN)", "Частота"])
        self.move_table.setRowCount(0)
        piece_names = {
            "K": "Король ♔", "Q": "Ферзь ♕", "R": "Ладья ♖",
            "B": "Слон ♗", "N": "Конь ♘", "P": "Пешка ♙",
            "k": "Король ♚", "q": "Ферзь ♛", "r": "Ладья ♜",
            "b": "Слон ♝", "n": "Конь ♞", "p": "Пешка ♟",
        }
        for item in self.move_dictionary_items:
            row = self.move_table.rowCount()
            self.move_table.insertRow(row)
            san_summary = ", ".join(
                f"{san} ×{count}" for san, count in
                sorted(item["san_counts"].items(), key=lambda pair: -pair[1])[:3])
            values = [
                piece_names.get(item["piece"], item["piece"]),
                item["from"], item["to"], san_summary, str(item["count"]),
            ]
            for col, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                self.move_table.setItem(row, col, cell)
        self.move_table.resizeRowsToContents()
        total = sum(x["count"] for x in self.move_dictionary_items)
        if from_square:
            piece_label = self.move_piece_combo.currentText()
            self.move_count_label.setText(
                f"{piece_label} с {from_square.upper()}: "
                f"{len(self.move_dictionary_items)} полей назначения | {total} ходов")
        else:
            self.move_count_label.setText(
                f"Разных ходов: {len(self.move_dictionary_items)} | "
                f"Записанных исполнений: {total}")
        self.move_detail.clear()
        self.move_board.clear_position()

    def show_move_detail(self):
        rows = self.move_table.selectionModel().selectedRows()
        if not rows:
            return
        item = self.move_dictionary_items[rows[0].row()]
        if not item["examples"]:
            return
        example = item["examples"][0]
        self.move_board.set_fen(example["fen"])
        self.move_board.set_arrows([(item["from"], item["to"])])
        piece_names = {
            "K": "белый король", "Q": "белый ферзь", "R": "белая ладья",
            "B": "белый слон", "N": "белый конь", "P": "белая пешка",
            "k": "чёрный король", "q": "чёрный ферзь", "r": "чёрная ладья",
            "b": "чёрный слон", "n": "чёрный конь", "p": "чёрная пешка",
        }
        san_summary = ", ".join(
            f"{san}: {count}" for san, count in
            sorted(item["san_counts"].items(), key=lambda pair: -pair[1]))
        self.move_detail.setPlainText(
            f"Фигура: {piece_names.get(item['piece'], item['piece'])}\n"
            f"Маршрут: {item['from']} → {item['to']} | "
            f"Всего исполнений в PGN: {item['count']}\n"
            f"SAN-варианты (с учётом шаха/взятия/превращения): {san_summary}\n"
            f"Пример хода: {example['san']}")

    def choose_engine(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите Stockfish", os.path.dirname(__file__))
        if path:
            self.engine_path = path
            self.engine_label.setText(os.path.basename(path))
            self.engine_label.setStyleSheet("color: #16803c;")

    # ------------------------------------------------------------------ #
    #  Объединение веток
    # ------------------------------------------------------------------ #
    def analyze_branches(self):
        if not self.graph.nodes:
            return
        self.progress.setRange(0, 0)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.branch_items = self.graph.branch_suggestions(
                player_color=self.player_color,
                min_frequency=self.freq_spin.value(),
                merge_only=self.merge_only_cb.isChecked(),
            )
            self.branch_table.setRowCount(0)
            for item in self.branch_items:
                row = self.branch_table.rowCount()
                self.branch_table.insertRow(row)
                values = [
                    item["kind"], item["position"], item["path_a"],
                    item["path_b"], item.get("path_c", ""),
                    f"{item.get('continuation_count', 0)} cont / "
                    f"{item.get('frequency', 0)} freq",
                    item["detail"],
                ]
                for col, value in enumerate(values):
                    cell = QTableWidgetItem(str(value))
                    cell.setToolTip(str(value))
                    if item["kind"] == "Слияние веток":
                        cell.setBackground(QColor("#d9f2df"))
                    elif item["kind"] == "Альтернативный ход":
                        cell.setBackground(QColor("#fff1cf"))
                    else:
                        cell.setBackground(QColor("#dceeff"))
                    self.branch_table.setItem(row, col, cell)
            self.branch_table.resizeRowsToContents()
        finally:
            QApplication.restoreOverrideCursor()
            self.progress.setRange(0, 1)
        self._set_status(
            f"Найдено предложений: {len(self.branch_items)} "
            f"(сторона: {'белые' if self.player_color else 'чёрные'})")
        if not self.branch_items:
            QMessageBox.information(
                self, "Анализ завершён",
                "Подходящих транспозиций или альтернативных ходов не найдено.\n"
                "Попробуйте снизить минимальную частоту позиции или отключить "
                "фильтр «Только слияния».")

    def show_branch_detail(self):
        rows = self.branch_table.selectionModel().selectedRows()
        if not rows:
            return
        item = self.branch_items[rows[0].row()]
        self.branch_detail.setPlainText(
            f"Тип: {item['kind']}\n"
            f"FEN позиции: {item['fen']}\n"
            f"Исходная ветка: {item['path_a'] or '(корневая позиция)'}\n"
            f"Предложенный следующий ход: {item['path_b']}\n"
            f"Ветка, к которой можно присоединиться: {item.get('path_c', '')}\n"
            f"Результат: {item['detail']}\n")
        self.branch_board.set_fen(item["fen"])

    def export_branches(self):
        if not self.branch_items:
            QMessageBox.information(self, "Экспорт", "Сначала выполните анализ веток.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить CSV", "branches.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh, delimiter=";")
                writer.writerow(["Тип", "FEN", "Исходная ветка", "Ход",
                                 "Целевая ветка", "Продолжений", "Частота",
                                 "Комментарий"])
                for item in self.branch_items:
                    writer.writerow([
                        item["kind"], item["position"], item["path_a"],
                        item["path_b"], item.get("path_c", ""),
                        item.get("continuation_count", 0),
                        item.get("frequency", 0), item["detail"],
                    ])
            self._set_status(f"Экспортировано: {path}")
        except Exception as exc:
            QMessageBox.critical(self, "Ошибка экспорта", str(exc))

    # ------------------------------------------------------------------ #
    #  Прямой поиск: база → FEN
    # ------------------------------------------------------------------ #
    def search_fen(self):
        fen = self.fen_input.text().strip()
        try:
            board = chess.Board(fen)
            if not board.is_valid():
                raise ValueError("FEN описывает некорректную шахматную позицию.")
        except Exception as exc:
            QMessageBox.warning(self, "Некорректная FEN", str(exc))
            return
        self.target_board.set_fen(fen)
        self.start_board.clear_position()
        self.progress.setRange(0, 0)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.search_results = self.graph.search_to_fen(
                fen, self.player_color, self.depth_spin.value())
            self.result_table.setRowCount(0)
            for result in self.search_results:
                row = self.result_table.rowCount()
                self.result_table.insertRow(row)
                first = result["moves"][0] if result["moves"] else ""
                values = [
                    str(result["plies"]),
                    result["prefix"] or "(начальная позиция)",
                    " ".join(result["moves"]),
                    first,
                    result["first_color"],
                    "Из PGN" if result["is_recorded_first"] else "Альтернатива",
                ]
                for col, value in enumerate(values):
                    cell = QTableWidgetItem(value)
                    cell.setToolTip(value)
                    if col == 5 and not result["is_recorded_first"]:
                        cell.setBackground(QColor("#fff1cf"))
                    self.result_table.setItem(row, col, cell)
            self.result_table.resizeRowsToContents()
        finally:
            QApplication.restoreOverrideCursor()
            self.progress.setRange(0, 1)
        self.eval_btn.setEnabled(bool(self.search_results) and bool(self.engine_path))
        self.eval_output.clear()
        self._set_status(
            f"Найдено путей к целевой позиции: {len(self.search_results)}")
        if not self.search_results:
            QMessageBox.information(
                self, "Пути не найдены",
                "В текущем графе не найден путь к этой FEN в пределах заданного "
                "числа полуходов.\nАльтернативы разрешены только на ваших ходах.")

    def show_search_detail(self):
        rows = self.result_table.selectionModel().selectedRows()
        self.eval_btn.setEnabled(bool(rows) and bool(self.engine_path))
        if not rows:
            return
        r = self.search_results[rows[0].row()]
        self.start_board.set_fen(r["start_fen"])
        target_fen = self.fen_input.text().strip()
        if target_fen:
            self.target_board.set_fen(target_fen)
        self.eval_output.setPlainText(
            f"Стартовая позиция: {r['start_fen']}\n"
            f"Путь в базе до неё: {r['prefix'] or '(начальная позиция)'}\n"
            f"Ходы к цели: {' '.join(r['moves'])}\n"
            f"Первый ход: {r['moves'][0]}\n"
            f"Первый ход на вашей стороне: "
            f"{'да' if r['first_color'] == 'моя' else 'нет'}\n"
            f"Первый ход записан в PGN: "
            f"{'да' if r['is_recorded_first'] else 'нет'}")

    def evaluate_selected(self):
        rows = self.result_table.selectionModel().selectedRows()
        if not rows:
            QMessageBox.information(self, "Выбор", "Сначала выберите найденный путь.")
            return
        if not self.engine_path or not os.path.exists(self.engine_path):
            QMessageBox.warning(self, "Stockfish", "Не найден исполняемый файл Stockfish.")
            return
        result = self.search_results[rows[0].row()]
        self.eval_btn.setEnabled(False)
        self.progress.setRange(0, 0)
        self.eval_output.append("\n\nStockfish анализирует позицию…")
        self.worker = EvaluationSequenceWorker(
            self.engine_path, result["start_fen"], result["ucis"], self.sf_depth.value())
        self.worker.finished_result.connect(self.on_evaluation_done)
        self.worker.failed.connect(self.on_evaluation_failed)
        self.worker.start()

    def on_evaluation_done(self, data):
        self.progress.setRange(0, 1)
        self.eval_btn.setEnabled(True)
        lines = ["\n\n--- Stockfish ---"]
        for title, info_list in data:
            lines.append(title)
            for i, info in enumerate(info_list, 1):
                score = ("мат" + str(info["mate"]) if info["mate"] is not None
                         else f"{info['score'] / 100:+.2f}"
                         if info["score"] is not None else "нет оценки")
                lines.append(f"  {i}. {score} | depth {info['depth']} | {info['pv']}")
        self.eval_output.append("\n".join(lines))
        self._set_status("Анализ Stockfish завершён.")

    def on_evaluation_failed(self, error):
        self.progress.setRange(0, 1)
        self.eval_btn.setEnabled(True)
        QMessageBox.critical(self, "Ошибка Stockfish", error)
        self._set_status("Ошибка анализа движком.")

    # ------------------------------------------------------------------ #
    #  Обратный поиск: FEN → база
    # ------------------------------------------------------------------ #
    def reverse_search(self):
        fen = self.rev_fen_input.text().strip()
        try:
            board = chess.Board(fen)
            if not board.is_valid():
                raise ValueError("FEN описывает некорректную шахматную позицию.")
        except Exception as exc:
            QMessageBox.warning(self, "Некорректная FEN", str(exc))
            return

        self.rev_start_board.set_fen(fen)
        self.rev_hit_board.clear_position()
        self.rev_detail.clear()
        self.progress.setRange(0, 0)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.reverse_results = self.graph.search_from_fen(
                fen, self.player_color, self.rev_depth_spin.value())
        finally:
            QApplication.restoreOverrideCursor()
            self.progress.setRange(0, 1)

        if self.rev_only_cont_cb.isChecked():
            self.reverse_results = [r for r in self.reverse_results
                                    if r["has_continuation"]]

        self.rev_table.setRowCount(0)
        for r in self.reverse_results:
            row = self.rev_table.rowCount()
            self.rev_table.insertRow(row)
            values = [
                str(r["plies"]),
                " ".join(r["moves"]),
                r["target_fen"],
                r["target_path_in_db"] or "(корень)",
                r["first_move"] + (" (мой)" if r["first_on_player_side"] else " (соперник)"),
                str(r["continuation_count"]),
                str(r["frequency"]),
            ]
            for col, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                if col == 5 and r["continuation_count"] == 0:
                    cell.setBackground(QColor("#f4f4f4"))
                if col == 4 and not r["first_on_player_side"]:
                    cell.setBackground(QColor("#fff1cf"))
                self.rev_table.setItem(row, col, cell)
        self.rev_table.resizeRowsToContents()

        self._set_status(
            f"Попаданий в базу: {len(self.reverse_results)} "
            f"(сторона: {'белые' if self.player_color else 'чёрные'})")
        if not self.reverse_results:
            QMessageBox.information(
                self, "Попаданий нет",
                "Из этой позиции за указанное число полуходов не удалось "
                "достичь ни одной позиции базы.\n"
                "Попробуйте увеличить «Макс. полуходов» или снять фильтр "
                "«Только с продолжением».")

    def show_reverse_detail(self):
        rows = self.rev_table.selectionModel().selectedRows()
        if not rows:
            return
        r = self.reverse_results[rows[0].row()]
        self.rev_hit_board.set_fen(r["target_fen"])
        self.rev_detail.setPlainText(
            f"Стартовая FEN: {r['start_fen']}\n"
            f"Путь к базе: {' '.join(r['moves'])}\n"
            f"Полуходов: {r['plies']}\n"
            f"Первая позиция базы (FEN): {r['target_fen']}\n"
            f"Путь в базе до неё: {r['target_path_in_db'] or '(корень)'}\n"
            f"Первый ход: {r['first_move']} "
            f"({'на вашей стороне' if r['first_on_player_side'] else 'на стороне соперника'})\n"
            f"Записанных продолжений из попадания: {r['continuation_count']}\n"
            f"Частота позиции в базе: {r['frequency']}")


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    window = MainWindow()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()