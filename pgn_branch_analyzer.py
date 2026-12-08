"""
PGN Branch Analyzer — анализ дебютной базы с учётом стороны репертуара
Requirements:
    pip install PyQt5 python-chess

Place stockfish.exe (Windows) or stockfish (Linux/macOS) next to this file.
Run:
    python pgn_branch_analyzer.py
"""
import os
import sys
import csv
import glob
from collections import defaultdict, deque

import chess
import chess.pgn
import chess.engine

from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QPainter, QPen
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QFileDialog, QTableWidget, QTableWidgetItem,
    QTabWidget, QTextEdit, QLineEdit, QSpinBox, QComboBox,
    QMessageBox, QProgressBar, QHeaderView, QGroupBox, QCheckBox
)


def position_key(board):
    """Position identity: piece placement, side to move, castling, en-passant."""
    return " ".join(board.fen().split()[:4])


class PositionGraph:
    """In-memory directed graph of positions and moves found in PGN games."""

    def __init__(self):
        self.nodes = {}                     # key -> representative FEN
        self.edges = defaultdict(dict)      # source -> {uci: destination}
        self.arrivals = defaultdict(list)   # key -> sample paths reaching this node
        self.node_frequency = defaultdict(int)  # key -> times visited across all games
        self.game_count = 0
        self.positions_seen = 0

    def add_game(self, game):
        self.game_count += 1
        board = game.board()
        root = position_key(board)
        self.nodes[root] = board.fen()

        def walk(node, current_board, current_path):
            key = position_key(current_board)
            self.nodes.setdefault(key, current_board.fen())
            self.node_frequency[key] += 1
            if len(self.arrivals[key]) < 12:
                sample = tuple(current_path)
                if sample not in self.arrivals[key]:
                    self.arrivals[key].append(sample)
            for child in node.variations:
                b = current_board.copy()
                san = b.san(child.move)
                uci = child.move.uci()
                b.push(child.move)
                dst = position_key(b)
                self.nodes.setdefault(dst, b.fen())
                self.edges[key][uci] = dst
                walk(child, b, current_path + [san])

        walk(game, board, [])
        self.positions_seen = len(self.nodes)

    def load_files(self, filenames):
        self.__init__()
        errors = []
        for filename in filenames:
            try:
                with open(filename, "r", encoding="utf-8", errors="replace") as handle:
                    while True:
                        game = chess.pgn.read_game(handle)
                        if game is None:
                            break
                        if game.errors:
                            errors.append(f"{os.path.basename(filename)}: " +
                                          "; ".join(str(e) for e in game.errors))
                        self.add_game(game)
            except Exception as exc:
                errors.append(f"{filename}: {exc}")
        return errors

    # ------------------------------------------------------------------ #
    #  Branch suggestions filtered by player color
    # ------------------------------------------------------------------ #
    def branch_suggestions(self, player_color, max_initial_plies=8,
                           min_frequency=1, merge_only=False):
        suggestions = []

        # --- 1. Transpositions between different move orders -------------
        for key, paths in self.arrivals.items():
            try:
                board = chess.Board(self.nodes[key])
            except ValueError:
                continue
            # Only interesting if it's *my* turn here and I have alternatives.
            if board.turn != player_color:
                continue
            # Deduplicate by the sequence of *my* moves only.
            distinct_my = {}
            for path in paths:
                if len(path) > max_initial_plies:
                    continue
                my_moves = tuple(
                    m for i, m in enumerate(path)
                    if (i % 2 == 0 and player_color == chess.WHITE) or
                       (i % 2 == 1 and player_color == chess.BLACK)
                )
                if my_moves and my_moves not in distinct_my:
                    distinct_my[my_moves] = path
            if len(distinct_my) >= 2:
                items = list(distinct_my.values())
                suggestions.append({
                    "kind": "Транспозиция",
                    "position": key,
                    "fen": self.nodes.get(key, ""),
                    "path_a": " ".join(items[0]),
                    "path_b": " ".join(items[1]),
                    "path_c": "",
                    "detail": ("Разные последовательности ходов соперника приводят "
                               "к одной позиции на вашем ходу. Достаточно изучить одну."),
                    "continuation_count": len(self.edges.get(key, {})),
                    "frequency": self.node_frequency.get(key, 0),
                })

        # --- 2. Alternative moves leading into existing branches ---------
        for key, fen in list(self.nodes.items()):
            try:
                board = chess.Board(fen)
            except ValueError:
                continue
            # Only allow changes on *my* turn.
            if board.turn != player_color:
                continue
            recorded = self.edges.get(key, {})
            source_path = " ".join(self._one_path(key))
            freq = self.node_frequency.get(key, 0)
            if freq < min_frequency:
                continue

            for move in list(board.legal_moves):
                uci = move.uci()
                if uci in recorded:
                    continue
                san = board.san(move)
                after = board.copy()
                after.push(move)
                dst = position_key(after)
                if dst not in self.nodes:
                    continue

                continuation_count = len(self.edges.get(dst, {}))
                arrival_count = len(self.arrivals.get(dst, []))
                is_merge = continuation_count > 0 or arrival_count > 1

                if not is_merge and merge_only:
                    continue

                destination_path = " ".join(self._one_path(dst))
                kind = "Слияние веток" if is_merge else "Альтернативный ход"
                if is_merge:
                    detail = (
                        f"Замена хода на {san} приводит в уже существующую ветку. "
                        f"Продолжений из целевой позиции: {continuation_count}; "
                        f"известных путей входа: {arrival_count}. "
                        "Можно использовать существующее продолжение."
                    )
                else:
                    detail = (f"Ход {san} приводит в позицию, уже встречающуюся в базе, "
                              "но у неё пока нет записанного продолжения.")

                suggestions.append({
                    "kind": kind,
                    "position": key,
                    "fen": fen,
                    "path_a": source_path,
                    "path_b": san,
                    "path_c": destination_path,
                    "detail": detail,
                    "move_uci": uci,
                    "destination": dst,
                    "continuation_count": continuation_count,
                    "frequency": freq,
                })

        # --- 3. Deduplicate ------------------------------------------------
        unique, seen = [], set()
        for item in suggestions:
            signature = (item["kind"], item["position"], item["path_a"],
                         item["path_b"], item.get("destination", ""))
            if signature not in seen:
                seen.add(signature)
                unique.append(item)

        priority = {"Слияние веток": 0, "Транспозиция": 1, "Альтернативный ход": 2}
        unique.sort(key=lambda x: (
            priority.get(x["kind"], 9),
            -x.get("continuation_count", 0),
            -x.get("frequency", 0),
            len(x.get("path_a", "").split())
        ))
        return unique

    def _one_path(self, target):
        paths = self.arrivals.get(target, [])
        return list(paths[0]) if paths else []

    # ------------------------------------------------------------------ #
    #  Search toward a FEN, alternatives only on player's turn
    # ------------------------------------------------------------------ #
    def search_to_fen(self, target_fen, player_color, max_plies=4, max_results=250):
        target_board = chess.Board(target_fen)
        target = position_key(target_board)
        results = []
        seen = set()

        for start_key, start_fen in self.nodes.items():
            try:
                start_board = chess.Board(start_fen)
            except ValueError:
                continue
            start_path = self._one_path(start_key)
            queue = deque([(start_board, [], start_key)])
            visited_depth = {start_key: 0}

            while queue:
                board, path, key = queue.popleft()
                depth = len(path)
                if depth >= max_plies:
                    continue

                candidate_moves = []
                recorded_uci = set(self.edges.get(key, {}).keys())
                for uci in recorded_uci:
                    try:
                        candidate_moves.append(chess.Move.from_uci(uci))
                    except ValueError:
                        pass
                # Alternatives only if it's the player's turn.
                if depth == 0 and board.turn == player_color:
                    for move in board.legal_moves:
                        if move.uci() not in recorded_uci:
                            temp = board.copy()
                            temp.push(move)
                            child_key = position_key(temp)
                            if child_key in self.nodes or child_key == target:
                                candidate_moves.append(move)

                for move in candidate_moves:
                    if move not in board.legal_moves:
                        continue
                    san = board.san(move)
                    nxt = board.copy()
                    nxt.push(move)
                    child_key = position_key(nxt)
                    new_path = path + [(san, move.uci())]
                    if child_key == target:
                        signature = (start_key, tuple(u for _, u in new_path))
                        if signature not in seen:
                            seen.add(signature)
                            first_color = "моя" if start_board.turn == player_color else "соперника"
                            results.append({
                                "start_key": start_key,
                                "start_fen": start_fen,
                                "prefix": " ".join(start_path),
                                "moves": [x[0] for x in new_path],
                                "ucis": [x[1] for x in new_path],
                                "plies": len(new_path),
                                "is_recorded_first": new_path[0][1] in self.edges.get(start_key, {}),
                                "first_color": first_color,
                            })
                        if len(results) >= max_results:
                            return sorted(results, key=lambda x: (x["plies"], x["prefix"]))
                    elif child_key in self.nodes and visited_depth.get(child_key, 999) > depth + 1:
                        visited_depth[child_key] = depth + 1
                        queue.append((nxt, new_path, child_key))
        results.sort(key=lambda x: (x["plies"], not x["is_recorded_first"], x["prefix"]))
        return results


class AnalysisWorker(QThread):
    finished_result = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, engine_path, fen, lines, depth, multipv=3):
        super().__init__()
        self.engine_path = engine_path
        self.fen = fen
        self.lines = lines
        self.depth = depth
        self.multipv = multipv

    def run(self):
        engine = None
        try:
            engine = chess.engine.SimpleEngine.popen_uci(self.engine_path)
            board = chess.Board(self.fen)
            info = engine.analyse(board, chess.engine.Limit(depth=self.depth),
                                  multipv=self.multipv)
            output = []
            for item in info if isinstance(info, list) else [info]:
                pv = item.get("pv", [])
                b = board.copy()
                san_line = []
                for move in pv[:self.lines]:
                    san_line.append(b.san(move))
                    b.push(move)
                score = item.get("score")
                pov = score.white() if score else None
                cp = pov.score(mate_score=100000) if pov else None
                output.append({
                    "score": cp,
                    "mate": pov.mate() if pov else None,
                    "pv": " ".join(san_line),
                    "depth": item.get("depth", self.depth)
                })
            self.finished_result.emit(output)
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            if engine:
                try:
                    engine.quit()
                except Exception:
                    pass


class EvaluationSequenceWorker(QThread):
    finished_result = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, engine_path, start_fen, ucis, depth):
        super().__init__()
        self.engine_path = engine_path
        self.start_fen = start_fen
        self.ucis = ucis
        self.depth = depth

    def run(self):
        engine = None
        try:
            engine = chess.engine.SimpleEngine.popen_uci(self.engine_path)
            board = chess.Board(self.start_fen)
            data = []
            for index, title in enumerate(["До первого хода", "После первого хода"]):
                infos = engine.analyse(board, chess.engine.Limit(depth=self.depth), multipv=3)
                infos = infos if isinstance(infos, list) else [infos]
                packed = []
                for info in infos:
                    score_obj = info.get("score")
                    score = score_obj.white() if score_obj else None
                    packed.append({
                        "score": score.score(mate_score=100000) if score else None,
                        "mate": score.mate() if score else None,
                        "pv": self._pv_san(board, info.get("pv", [])),
                        "depth": info.get("depth", self.depth)
                    })
                data.append((title, packed))
                if index == 0 and self.ucis:
                    move = chess.Move.from_uci(self.ucis[0])
                    if move not in board.legal_moves:
                        raise ValueError("Предложенный первый ход оказался нелегальным.")
                    board.push(move)
            self.finished_result.emit(data)
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            if engine:
                try:
                    engine.quit()
                except Exception:
                    pass

    @staticmethod
    def _pv_san(board, pv):
        b = board.copy()
        san = []
        for move in pv[:12]:
            san.append(b.san(move))
            b.push(move)
        return " ".join(san)


class ChessBoardWidget(QWidget):
    """Unicode chessboard with orientation support."""

    PIECES = {
        "K": "♔", "Q": "♕", "R": "♖", "B": "♗", "N": "♘", "P": "♙",
        "k": "♚", "q": "♛", "r": "♜", "b": "♝", "n": "♞", "p": "♟",
    }

    def __init__(self, title="Позиция", orientation=chess.WHITE, parent=None):
        super().__init__(parent)
        self.title = title
        self.board = chess.Board()
        self.has_position = False
        self.orientation = orientation
        self.setMinimumSize(220, 250)
        self.setSizePolicy(self.sizePolicy().Expanding, self.sizePolicy().Preferred)

    def set_fen(self, fen):
        try:
            self.board = chess.Board(fen)
            self.has_position = True
        except Exception:
            self.has_position = False
        self.update()

    def set_orientation(self, orientation):
        self.orientation = orientation
        self.update()

    def clear_position(self):
        self.has_position = False
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), self.palette().window())
        margin = 8
        title_h = 25
        available_w = self.width() - 2 * margin
        available_h = self.height() - title_h - 2 * margin - 14
        size = max(8, min(available_w, available_h))
        x0 = (self.width() - size) / 2
        y0 = title_h + margin + max(0, (available_h - size) / 2)

        painter.setPen(self.palette().text().color())
        painter.setFont(QFont("Arial", 10, QFont.Bold))
        painter.drawText(margin, 2, self.width() - 2 * margin, title_h,
                         Qt.AlignCenter, self.title)

        if not self.has_position:
            painter.setFont(QFont("Arial", 10))
            painter.drawText(self.rect(), Qt.AlignCenter, "Позиция не выбрана")
            return

        cell = size / 8
        light = QColor("#f0d9b5")
        dark = QColor("#b58863")
        for rank in range(8):
            for file_idx in range(8):
                rect_x = x0 + file_idx * cell
                rect_y = y0 + rank * cell
                color = light if (rank + file_idx) % 2 == 0 else dark
                painter.fillRect(int(rect_x), int(rect_y), int(cell + 1),
                                 int(cell + 1), color)
                # Flip coordinates when oriented to black.
                if self.orientation == chess.WHITE:
                    sq_file = file_idx
                    sq_rank = 7 - rank
                else:
                    sq_file = 7 - file_idx
                    sq_rank = rank
                square = chess.square(sq_file, sq_rank)
                piece = self.board.piece_at(square)
                if piece:
                    glyph = self.PIECES[piece.symbol()]
                    font_size = max(12, int(cell * 0.76))
                    painter.setFont(QFont("DejaVu Sans", font_size))
                    if piece.color == chess.WHITE:
                        painter.setPen(QPen(QColor("#222222"), 1))
                    else:
                        painter.setPen(QColor("#111111"))
                    painter.drawText(int(rect_x), int(rect_y), int(cell),
                                     int(cell), Qt.AlignCenter, glyph)

        painter.setPen(self.palette().text().color())
        painter.setFont(QFont("Arial", 8))
        painter.drawText(int(x0), int(y0 + size + 1), int(size), 12,
                         Qt.AlignCenter,
                         "Ход белых" if self.board.turn == chess.WHITE else "Ход чёрных")


def find_stockfish():
    base = os.path.dirname(os.path.abspath(__file__))
    names = ["stockfish.exe", "stockfish", "Stockfish.exe", "Stockfish"]
    for name in names:
        path = os.path.join(base, name)
        if os.path.isfile(path):
            return path
    candidates = (glob.glob(os.path.join(base, "stockfish*")) +
                  glob.glob(os.path.join(base, "Stockfish*")))
    for path in candidates:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return ""


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("PGN Branch Analyzer — анализ дебютной базы")
        self.resize(1320, 860)
        self.graph = PositionGraph()
        self.branch_items = []
        self.search_results = []
        self.worker = None
        self.engine_path = find_stockfish()
        self.player_color = chess.WHITE
        self._build_ui()
        self._set_status("Загрузите PGN-файлы для построения графа позиций.")

    # ------------------------------------------------------------------ #
    #  UI
    # ------------------------------------------------------------------ #
    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)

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
        self.engine_label = QLabel(os.path.basename(self.engine_path) if self.engine_path else "не найден")
        self.engine_label.setStyleSheet("color: #16803c;" if self.engine_path else "color: #b45309;")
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

        # ---------------- Branch tab ----------------
        branch_tab = QWidget()
        branch_layout = QVBoxLayout(branch_tab)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel(
            "Предлагаются изменения только на ваших ходах; ходы соперника берутся из PGN."
        ))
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

        # ---------------- FEN search tab ----------------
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

        self.progress = QProgressBar()
        self.progress.setMaximumHeight(12)
        self.progress.setRange(0, 1)
        layout.addWidget(self.progress)
        self.status = QLabel()
        layout.addWidget(self.status)

    def _set_status(self, text):
        self.status.setText(text)

    # ------------------------------------------------------------------ #
    #  Color / orientation handling
    # ------------------------------------------------------------------ #
    def on_color_changed(self):
        self.player_color = self.color_combo.currentData()
        for board in (self.branch_board, self.start_board, self.target_board):
            board.set_orientation(self.player_color)
        # Invalidate previous results so the user re-runs with new filter.
        self.search_results = []
        self.result_table.setRowCount(0)
        self.eval_output.clear()
        self.eval_btn.setEnabled(False)
        if self.graph.positions_seen:
            self._set_status(
                "Сторона изменена. Перезапустите «Анализ веток» или «Найти пути».")
        else:
            self._set_status("Сторона изменена. Загрузите PGN-файлы.")

    # ------------------------------------------------------------------ #
    #  Loading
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
        message = (f"Загружено файлов: {len(files)}. {self.graph.game_count} партий, "
                   f"{self.graph.positions_seen} уникальных позиций.")
        if errors:
            message += "\n\nПредупреждения:\n" + "\n".join(errors[:12])
        QMessageBox.information(self, "Загрузка PGN", message)
        self._set_status("Граф позиций построен в памяти.")

    def choose_engine(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите Stockfish", os.path.dirname(__file__))
        if path:
            self.engine_path = path
            self.engine_label.setText(os.path.basename(path))
            self.engine_label.setStyleSheet("color: #16803c;")

    # ------------------------------------------------------------------ #
    #  Branch analysis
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
                    str(item.get("continuation_count", 0)) + " cont / "
                    + str(item.get("frequency", 0)) + " freq",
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
            f"Результат: {item['detail']}\n"
        )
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
                                 "Целевая ветка", "Продолжений", "Частота", "Комментарий"])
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
    #  FEN search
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
        self._set_status(f"Найдено путей к целевой позиции: {len(self.search_results)}")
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
            f"Первый ход на вашей стороне: {'да' if r['first_color'] == 'моя' else 'нет'}\n"
            f"Первый ход записан в PGN: {'да' if r['is_recorded_first'] else 'нет'}"
        )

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


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    window = MainWindow()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()