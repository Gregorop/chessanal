"""
pgn_core.py — логика PGN Branch Analyzer.

Содержит:
  * position_key
  * PositionGraph  (граф позиций, прямой и обратный поиск)
  * AnalysisWorker / EvaluationSequenceWorker  (фоновые задачи Stockfish)
  * ChessBoardWidget  (отрисовка доски с ориентацией)
  * find_stockfish
"""
import os
import glob
from collections import defaultdict, deque

import chess
import chess.pgn
import chess.engine

from PyQt5.QtCore import Qt, QThread, pyqtSignal, QPointF
from PyQt5.QtGui import QColor, QFont, QPainter, QPen
from PyQt5.QtWidgets import QWidget


# ---------------------------------------------------------------------- #
#  Утилиты
# ---------------------------------------------------------------------- #
def position_key(board):
    """Идентичность позиции: фигуры, чей ход, рокировки, взятие на проходе."""
    return " ".join(board.fen().split()[:4])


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


# ---------------------------------------------------------------------- #
#  Граф позиций
# ---------------------------------------------------------------------- #
class PositionGraph:
    """Направленный граф позиций и ходов, собранный из PGN."""

    def __init__(self):
        self.nodes = {}                          # key -> FEN
        self.edges = defaultdict(dict)           # key -> {uci: dst_key}
        self.arrivals = defaultdict(list)        # key -> [tuple(san), ...]
        self.node_frequency = defaultdict(int)   # key -> сколько раз встречалась
        # (символ фигуры, откуда, куда, превращение) -> агрегированная статистика.
        self.move_stats = {}
        self.game_count = 0
        self.positions_seen = 0

    # -------------------- загрузка --------------------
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
                piece = b.piece_at(child.move.from_square)
                if piece is not None:
                    move = child.move
                    stat_key = (piece.symbol(), move.from_square, move.to_square,
                                move.promotion)
                    stat = self.move_stats.setdefault(stat_key, {
                        "piece": piece.symbol(),
                        "from": chess.square_name(move.from_square),
                        "to": chess.square_name(move.to_square),
                        "promotion": chess.piece_symbol(move.promotion)
                                      if move.promotion else "",
                        "count": 0,
                        "san_counts": defaultdict(int),
                        "examples": [],
                    })
                    stat["count"] += 1
                    stat["san_counts"][san] += 1
                    if len(stat["examples"]) < 12:
                        stat["examples"].append({
                            "fen": b.fen(),
                            "san": san,
                            "uci": uci,
                        })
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

    # -------------------- словарь ходов --------------------
    def get_move_dictionary(self, piece_symbol=None):
        """Возвращает агрегированные ходы; при необходимости фильтрует по фигуре."""
        items = []
        for stat in self.move_stats.values():
            if piece_symbol and stat["piece"] != piece_symbol:
                continue
            item = dict(stat)
            item["san_counts"] = dict(stat["san_counts"])
            item["examples"] = list(stat["examples"])
            items.append(item)
        items.sort(key=lambda x: (-x["count"], x["piece"], x["from"], x["to"]))
        return items

    # -------------------- вспомогательное --------------------
    def _one_path(self, target):
        paths = self.arrivals.get(target, [])
        return list(paths[0]) if paths else []

    # -------------------- прямой поиск: база -> FEN --------------------
    def search_to_fen(self, target_fen, player_color, max_plies=4, max_results=250):
        """
        Из каждой позиции базы ищем путь К указанной FEN.
        Альтернативные первые ходы разрешены только на вашей стороне.
        """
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
                            first_color = ("моя" if start_board.turn == player_color
                                           else "соперника")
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

    # -------------------- обратный поиск: FEN -> база --------------------
    def search_from_fen(self, start_fen, player_color, max_plies=4,
                        max_results=250, max_visited=200_000):
        """
        BFS из указанной FEN. Ищем пути (до max_plies), которые попадают
        в позицию, уже присутствующую в базе.

        На обеих сторонах разрешены ЛЮБЫЕ легальные ходы.
        player_color используется только для пометки, чей был первый ход
        в найденном пути (для UI).
        """
        start_board = chess.Board(start_fen)
        start_key = position_key(start_board)
        results = []
        seen = set()
        visited_count = 0

        queue = deque([(start_board, [], start_key)])
        visited_depth = {start_key: 0}

        while queue:
            board, path, key = queue.popleft()
            visited_count += 1
            if visited_count > max_visited:
                break

            depth = len(path)

            if depth > 0 and key in self.nodes:
                signature = (start_key, tuple(u for _, u in path))
                if signature not in seen:
                    seen.add(signature)
                    results.append({
                        "start_key": start_key,
                        "start_fen": start_fen,
                        "target_key": key,
                        "target_fen": self.nodes[key],
                        "target_path_in_db": " ".join(self._one_path(key)),
                        "moves": [x[0] for x in path],
                        "ucis": [x[1] for x in path],
                        "plies": depth,
                        "first_move": path[0][0],
                        "first_on_player_side": (start_board.turn == player_color),
                        "has_continuation": len(self.edges.get(key, {})) > 0,
                        "continuation_count": len(self.edges.get(key, {})),
                        "frequency": self.node_frequency.get(key, 0),
                    })
                    if len(results) >= max_results:
                        break

            if depth >= max_plies:
                continue

            # В обратном поиске разрешены любые легальные ходы на обеих сторонах.
            for move in board.legal_moves:
                san = board.san(move)
                nxt = board.copy()
                nxt.push(move)
                child_key = position_key(nxt)
                new_depth = depth + 1
                if visited_depth.get(child_key, 999) > new_depth:
                    visited_depth[child_key] = new_depth
                    queue.append((nxt, path + [(san, move.uci())], child_key))

        results.sort(key=lambda x: (
            x["plies"],
            not x["has_continuation"],
            -x["continuation_count"],
            -x["frequency"],
        ))
        return results

    # -------------------- предложения по объединению веток --------------------
    def branch_suggestions(self, player_color, max_initial_plies=8,
                           min_frequency=1, merge_only=False):
        suggestions = []

        # 1. Транспозиции между разными порядками ходов.
        for key, paths in self.arrivals.items():
            try:
                board = chess.Board(self.nodes[key])
            except ValueError:
                continue
            if board.turn != player_color:
                continue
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

        # 2. Альтернативные ходы, ведущие в существующие ветки.
        for key, fen in list(self.nodes.items()):
            try:
                board = chess.Board(fen)
            except ValueError:
                continue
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

        # 3. Дедупликация и сортировка.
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


# ---------------------------------------------------------------------- #
#  Фоновые задачи Stockfish
# ---------------------------------------------------------------------- #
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


# ---------------------------------------------------------------------- #
#  Виджет шахматной доски
# ---------------------------------------------------------------------- #
class ChessBoardWidget(QWidget):
    """Юникод-доска с поддержкой ориентации (переворот за чёрных)."""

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
        self.arrows = []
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

    def set_arrows(self, arrows):
        """arrows: iterable of (from_square, to_square), например ('e2', 'e4')."""
        self.arrows = list(arrows or [])
        self.update()

    def clear_position(self):
        self.has_position = False
        self.arrows = []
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

        # Стрелки выбранного хода поверх доски.
        import math
        for from_name, to_name in self.arrows:
            try:
                from_sq = chess.parse_square(from_name)
                to_sq = chess.parse_square(to_name)
            except ValueError:
                continue

            def square_center(square):
                file_idx = chess.square_file(square)
                rank_idx = chess.square_rank(square)
                if self.orientation == chess.WHITE:
                    col, row = file_idx, 7 - rank_idx
                else:
                    col, row = 7 - file_idx, rank_idx
                return QPointF(x0 + (col + 0.5) * cell,
                               y0 + (row + 0.5) * cell)

            start = square_center(from_sq)
            end = square_center(to_sq)
            dx, dy = end.x() - start.x(), end.y() - start.y()
            length = math.hypot(dx, dy)
            if length < 1:
                continue
            ux, uy = dx / length, dy / length
            head = max(9.0, cell * 0.22)
            tip = QPointF(end.x() - ux * cell * 0.12,
                          end.y() - uy * cell * 0.12)
            painter.setPen(QPen(QColor(20, 130, 65, 220),
                                max(3, int(cell * 0.075)),
                                Qt.SolidLine, Qt.RoundCap))
            painter.drawLine(start, tip)
            left = QPointF(tip.x() - ux * head - uy * head * 0.55,
                           tip.y() - uy * head + ux * head * 0.55)
            right = QPointF(tip.x() - ux * head + uy * head * 0.55,
                            tip.y() - uy * head - ux * head * 0.55)
            painter.drawLine(tip, left)
            painter.drawLine(tip, right)

        painter.setPen(self.palette().text().color())
        painter.setFont(QFont("Arial", 8))
        painter.drawText(int(x0), int(y0 + size + 1), int(size), 12,
                         Qt.AlignCenter,
                         "Ход белых" if self.board.turn == chess.WHITE else "Ход чёрных")