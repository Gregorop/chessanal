import sys
import os

os.environ["QT_LOGGING_RULES"] = "qt.qpa.fonts=false"

import chess
import chess.pgn
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QTextEdit, QLineEdit, QLabel, QFileDialog, QMessageBox,
    QSizePolicy
)
from PyQt5.QtGui import QFont, QPainter, QColor, QPen
from PyQt5.QtCore import QThread, pyqtSignal, Qt, QRectF, QSize


# ----------------------------- Метрика похожести: совпадение фигур -----------------------------
def count_matching_pieces(b1, b2):
    """Сколько полей заняты одинаковой фигурой того же цвета в обеих позициях."""
    n = 0
    for sq in chess.SQUARES:
        p1 = b1.piece_at(sq)
        p2 = b2.piece_at(sq)
        if p1 is not None and p2 is not None and p1 == p2:
            n += 1
    return n

MAX_PIECES = 32  # начальная расстановка

def similarity_score(b1, b2):
    """Похожесть = (совпавших фигур) / 32, в диапазоне 0..1."""
    return count_matching_pieces(b1, b2) / MAX_PIECES


# ----------------------------- Виджет доски -----------------------------
class BoardWidget(QWidget):
    UNICODE = {
        (chess.WHITE, chess.KING): "♔", (chess.WHITE, chess.QUEEN): "♕",
        (chess.WHITE, chess.ROOK): "♖", (chess.WHITE, chess.BISHOP): "♗",
        (chess.WHITE, chess.KNIGHT): "♘", (chess.WHITE, chess.PAWN): "♙",
        (chess.BLACK, chess.KING): "♚", (chess.BLACK, chess.QUEEN): "♛",
        (chess.BLACK, chess.ROOK): "♜", (chess.BLACK, chess.BISHOP): "♝",
        (chess.BLACK, chess.KNIGHT): "♞", (chess.BLACK, chess.PAWN): "♟",
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.board = chess.Board()
        self.title = ""
        self.subtitle = ""
        self.highlight_squares = set()
        self.flipped = False
        self.setMinimumSize(150, 190)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def set_position(self, board, title="", subtitle="",
                     highlight_squares=None, flipped=False):
        self.board = board.copy()
        self.title = title
        self.subtitle = subtitle
        self.highlight_squares = set(highlight_squares or [])
        self.flipped = flipped
        self.update()

    def sizeHint(self):
        return QSize(150, 190)

    def paintEvent(self, event):
        painter = QPainter(self)
        w, h = self.width(), self.height()
        title_h, sub_h = 20, 20
        board_size = min(w, h - title_h - sub_h)
        sq = board_size / 8.0
        ox = (w - board_size) / 2.0
        oy = title_h

        painter.setPen(QColor(20, 20, 20))
        painter.setFont(QFont("Arial", 8))
        painter.drawText(QRectF(0, 0, w, title_h), Qt.AlignHCenter | Qt.AlignVCenter, self.title[:32])
        painter.drawText(QRectF(0, h - sub_h, w, sub_h), Qt.AlignHCenter | Qt.AlignVCenter, self.subtitle[:38])

        light, dark = QColor(240, 217, 181), QColor(181, 136, 99)
        highlight = QColor(120, 200, 120, 200)

        for row in range(8):
            for col in range(8):
                file = col if not self.flipped else 7 - col
                rank_idx = 7 - row if not self.flipped else row
                sq_idx = chess.square(file, rank_idx)
                color = light if (row + col) % 2 == 0 else dark
                rect = QRectF(ox + col * sq, oy + row * sq, sq, sq)
                painter.fillRect(rect, color)
                if sq_idx in self.highlight_squares:
                    painter.fillRect(rect, highlight)
                painter.setPen(QPen(QColor(60, 60, 60), 0.5))
                painter.drawRect(rect)

        painter.setFont(QFont("DejaVu Sans", max(8, int(sq * 0.7))))
        for row in range(8):
            for col in range(8):
                file = col if not self.flipped else 7 - col
                rank_idx = 7 - row if not self.flipped else row
                sq_idx = chess.square(file, rank_idx)
                piece = self.board.piece_at(sq_idx)
                if piece is None:
                    continue
                ch = self.UNICODE[(piece.color, piece.piece_type)]
                rect = QRectF(ox + col * sq, oy + row * sq, sq, sq)
                painter.setPen(QColor(0, 0, 0))
                painter.drawText(rect, Qt.AlignCenter, ch)
        painter.end()


# ----------------------------- Книга: позиция -> сделанный ход -----------------------------
class BookEntry:
    __slots__ = ("board", "fen", "move", "san", "from_sq", "to_sq", "ply", "turn")
    def __init__(self, board, move, san, ply):
        self.board = board.copy()
        self.fen = board.fen()
        self.move = move
        self.san = san
        self.from_sq = move.from_square
        self.to_sq = move.to_square
        self.ply = ply
        self.turn = board.turn  # чей ход в этой позиции


# ----------------------------- Фоновый поток поиска -----------------------------
class SearchWorker(QThread):
    log_signal = pyqtSignal(str)
    result_signal = pyqtSignal(dict)

    def __init__(self, pgn_path, target_fen):
        super().__init__()
        self.pgn_path = pgn_path
        self.target_fen = target_fen
        self.entries = []
        self.stop_requested = False

    def log(self, msg):
        self.log_signal.emit(msg)

    def collect_book(self, game):
        """Собираем позиции и ход из каждой, сохраняя чей ход."""
        def dfs(node):
            board = node.board()
            ply = board.ply()
            for var in node.variations:
                parent_board = node.board()
                move = var.move
                try:
                    san = parent_board.san(move)
                except Exception:
                    san = move.uci()
                self.entries.append(BookEntry(parent_board, move, san, ply))
                dfs(var)
        dfs(game)

    def run(self):
        try:
            with open(self.pgn_path, encoding="utf-8") as f:
                game = chess.pgn.read_game(f)
            if not game:
                self.log("Ошибка: не удалось разобрать PGN")
                return
            self.collect_book(game)
            self.log(f"В книге {len(self.entries)} записей (позиция → сделанный ход)")

            if self.stop_requested:
                return
            self.search_similar(self.target_fen)
        except Exception as e:
            self.log(f"Исключение: {e}")

    def search_similar(self, fen):
        board = chess.Board(fen)
        side = "белые" if board.turn == chess.WHITE else "чёрные"
        self.log(f"\nНовая позиция (ход {side}): {fen}")

        # фильтр: только позиции книги, где ход того же цвета
        same_turn_entries = [e for e in self.entries if e.turn == board.turn]
        self.log(f"Книжных позиций с ходом {side}: {len(same_turn_entries)} "
                 f"(из {len(self.entries)} всего)")

        if not same_turn_entries:
            self.log("Нет ни одной книжной позиции с ходом этого цвета.")
            self.result_signal.emit({
                "base_fen": board.fen(),
                "base_turn": side,
                "flipped": (board.turn == chess.BLACK),
                "top3": [],
            })
            return

        scored = []
        for e in same_turn_entries:
            if self.stop_requested:
                return
            matched = count_matching_pieces(board, e.board)
            scored.append((matched, e))
        # сортировка: по числу совпавших фигур (убывание)
        scored.sort(key=lambda t: t[0], reverse=True)
        top3 = scored[:3]

        self.log(f"\nТоп-3 похожих позиций книги (по числу совпавших фигур):")
        for i, (matched, e) in enumerate(top3, 1):
            move_no = e.ply // 2 + 1
            mv_side = "белые" if e.ply % 2 == 0 else "чёрные"
            self.log(f"  {i}. совпало {matched}/{MAX_PIECES} фигур "
                     f"(пох. {matched/MAX_PIECES:.3f})  "
                     f"ход в книге: {e.san}  (позиция на {move_no}-м ходу, ход {mv_side})")

        flipped = (board.turn == chess.BLACK)

        self.result_signal.emit({
            "base_fen": board.fen(),
            "base_turn": side,
            "flipped": flipped,
            "top3": [
                {
                    "fen": e.fen,
                    "san": e.san,
                    "from_sq": e.from_sq,
                    "to_sq": e.to_sq,
                    "matched": matched,
                    "sim": matched / MAX_PIECES,
                    "ply": e.ply,
                }
                for matched, e in top3
            ],
        })

    def stop(self):
        self.stop_requested = True


# ----------------------------- Главное окно -----------------------------
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Похожие позиции из дебютной книги")
        self.setGeometry(100, 100, 1300, 800)

        self.pgn_path = ""
        self.worker = None
        self.base_widget = None
        self.similar_widgets = []
        self.init_ui()

    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)

        path_layout = QHBoxLayout()
        self.btn_pgn = QPushButton("Выбрать файл PGN")
        self.btn_pgn.clicked.connect(self.select_pgn)
        self.lbl_pgn = QLabel("не выбран")
        path_layout.addWidget(self.btn_pgn)
        path_layout.addWidget(self.lbl_pgn, 1)
        main_layout.addLayout(path_layout)

        fen_layout = QHBoxLayout()
        fen_layout.addWidget(QLabel("FEN новой позиции:"))
        self.fen_input = QLineEdit()
        self.fen_input.setPlaceholderText("Вставьте FEN позиции, которой нет в PGN")
        fen_layout.addWidget(self.fen_input, 1)
        main_layout.addLayout(fen_layout)

        btn_layout = QHBoxLayout()
        self.btn_analyze = QPushButton("Найти 3 похожие позиции")
        self.btn_analyze.clicked.connect(self.start_search)
        self.btn_stop = QPushButton("Остановить")
        self.btn_stop.clicked.connect(self.stop_search)
        self.btn_stop.setEnabled(False)
        btn_layout.addWidget(self.btn_analyze)
        btn_layout.addWidget(self.btn_stop)
        main_layout.addLayout(btn_layout)

        self.hint_label = QLabel("—")
        self.hint_label.setStyleSheet("font-weight: bold; font-size: 14px;")
        self.hint_label.setWordWrap(True)
        main_layout.addWidget(self.hint_label)

        boards_layout = QHBoxLayout()
        boards_layout.setSpacing(6)
        self.base_widget = BoardWidget()
        self.base_widget.set_position(chess.Board(), title="Новая позиция", subtitle="—")
        boards_layout.addWidget(self.base_widget)

        arrow = QLabel("→")
        arrow.setAlignment(Qt.AlignCenter)
        arrow.setFixedWidth(16)
        boards_layout.addWidget(arrow)

        for i in range(3):
            bw = BoardWidget()
            self.similar_widgets.append(bw)
            boards_layout.addWidget(bw)
        boards_layout.addStretch(1)
        main_layout.addLayout(boards_layout)

        self.log_area = QTextEdit()
        self.log_area.setReadOnly(True)
        self.log_area.setMinimumHeight(180)
        main_layout.addWidget(self.log_area, 1)

    def select_pgn(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выберите PGN", filter="PGN (*.pgn)")
        if path:
            self.pgn_path = path
            self.lbl_pgn.setText(os.path.basename(path))

    def start_search(self):
        if not self.pgn_path:
            QMessageBox.warning(self, "Не хватает данных", "Сначала выберите файл PGN")
            return
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "Идёт поиск", "Дождитесь завершения")
            return
        fen = self.fen_input.text().strip()
        if not fen:
            QMessageBox.warning(self, "Нет FEN", "Введите FEN новой позиции")
            return
        try:
            chess.Board(fen)
        except Exception:
            QMessageBox.warning(self, "Неверный FEN", "Проверьте формат FEN")
            return

        self.log_area.clear()
        self.hint_label.setText("Поиск…")
        self.btn_analyze.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.worker = SearchWorker(self.pgn_path, fen)
        self.worker.log_signal.connect(self.append_log)
        self.worker.result_signal.connect(self.on_result)
        self.worker.finished.connect(self.on_finished)
        self.worker.start()

    def append_log(self, msg):
        self.log_area.append(msg)

    def on_result(self, data):
        flipped = data["flipped"]
        if data["top3"]:
            self.hint_label.setText(
                f"Новая позиция — ход {data['base_turn']}. "
                f"Найдено {len(data['top3'])} похожих позиций книги "
                f"(ход того же цвета). Доски ориентированы "
                f"{'со стороны чёрных' if flipped else 'со стороны белых'}."
            )
        else:
            self.hint_label.setText(
                f"Новая позиция — ход {data['base_turn']}. "
                f"В книге нет позиций с ходом этого цвета."
            )
        self.base_widget.set_position(
            chess.Board(data["base_fen"]),
            title=f"Новая позиция ({data['base_turn']})",
            subtitle="—",
            flipped=flipped,
        )

        top3 = data["top3"]
        for i in range(3):
            bw = self.similar_widgets[i]
            if i < len(top3):
                r = top3[i]
                hl = {r["from_sq"], r["to_sq"]}
                ply = r["ply"]
                move_no = ply // 2 + 1
                side = "белые" if ply % 2 == 0 else "чёрные"
                bw.set_position(
                    chess.Board(r["fen"]),
                    title=f"{i+1}. {r['san']} (совпало {r['matched']}/{MAX_PIECES})",
                    subtitle=f"позиция на {move_no}-м ходу, ход {side}",
                    highlight_squares=hl,
                    flipped=flipped,
                )
            else:
                bw.set_position(chess.Board(), title=f"{i+1}. —", subtitle="—", flipped=flipped)

    def on_finished(self):
        self.btn_analyze.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.worker = None

    def stop_search(self):
        if self.worker is not None and self.worker.isRunning():
            self.btn_stop.setEnabled(False)
            self.worker.stop()

    def closeEvent(self, event):
        if self.worker is not None and self.worker.isRunning():
            self.worker.stop()
            if not self.worker.wait(10000):
                self.worker.terminate()
                self.worker.wait(1000)
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setFont(QFont("Arial", 10))
    win = MainWindow()
    win.show()
    sys.exit(app.exec_())