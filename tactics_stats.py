import chess
import chess.pgn
import chess.engine
import sys
import csv
from collections import Counter

ENGINE_PATH = sys.argv[1]
PGN_PATH    = sys.argv[2]
MY_NAME     = sys.argv[3].strip().lower()

THINK_TIME  = float(sys.argv[4]) if len(sys.argv) > 4 else 0.12
DROP_CP     = int(sys.argv[5]) if len(sys.argv) > 5 else 250
MATE_MAX    = int(sys.argv[6]) if len(sys.argv) > 6 else 3
THREADS     = int(sys.argv[7]) if len(sys.argv) > 7 else 16

PIECE_VALUE = {
    chess.PAWN: 1,
    chess.KNIGHT: 3,
    chess.BISHOP: 3,
    chess.ROOK: 5,
    chess.QUEEN: 9,
    chess.KING: 0,
}

def phase(ply: int) -> str:
    if ply < 20: return "opening"
    if ply < 60: return "middlegame"
    return "endgame"

def pov_cp(score: chess.engine.PovScore):
    if score.is_mate():
        return None, score.mate()
    return score.score(), None

def material(board: chess.Board, color: chess.Color) -> int:
    s = 0
    for ptype, val in PIECE_VALUE.items():
        if ptype == chess.KING: continue
        s += len(board.pieces(ptype, color)) * val
    return s

def move_gives_check(board_before: chess.Board, move: chess.Move) -> bool:
    b = board_before.copy(stack=False)
    b.push(move)
    return b.is_check()

def is_capture(board_before: chess.Board, move: chess.Move) -> bool:
    return board_before.is_capture(move)

def is_sacrifice(board_before: chess.Board, mover: chess.Color, pv_moves: list[chess.Move]) -> bool:
    # Heuristic: after best move, you can be down material but the PV quickly regains advantage.
    if not pv_moves:
        return False
    b0 = board_before.copy(stack=False)
    mat0 = material(b0, mover) - material(b0, not mover)

    b = board_before.copy(stack=False)
    b.push(pv_moves[0])
    mat1 = material(b, mover) - material(b, not mover)

    # down material immediately by >=3
    if (mat1 - mat0) > -3:
        return False

    # after a few PV plies, does it recover?
    for m in pv_moves[1:5]:
        if m not in b.legal_moves:
            break
        b.push(m)
    mat5 = material(b, mover) - material(b, not mover)

    return (mat5 - mat0) >= 0  # recovered to at least equal (rough)

def is_fork(after_best: chess.Board, mover: chess.Color, best_move: chess.Move) -> bool:
    sq = best_move.to_square
    targets = 0
    for tsq, pc in after_best.piece_map().items():
        if pc.color == (not mover) and pc.piece_type != chess.KING:
            if PIECE_VALUE.get(pc.piece_type, 0) >= 3 and sq in after_best.attackers(mover, tsq):
                targets += 1
    ksq = after_best.king(not mover)
    attacks_king = ksq is not None and sq in after_best.attackers(mover, ksq)
    return targets >= 2 or (attacks_king and targets >= 1)

def is_pin(after_best: chess.Board, mover: chess.Color) -> bool:
    enemy = not mover
    for sq, pc in after_best.piece_map().items():
        if pc.color == enemy and pc.piece_type != chess.KING:
            if after_best.is_pinned(enemy, sq):
                return True
    return False

def is_skewer(after_best: chess.Board, mover: chess.Color, best_move: chess.Move) -> bool:
    piece = after_best.piece_at(best_move.to_square)
    if not piece or piece.color != mover:
        return False
    if piece.piece_type not in (chess.BISHOP, chess.ROOK, chess.QUEEN):
        return False

    enemy = not mover
    from_sq = best_move.to_square
    for mid_sq in after_best.attacks(from_sq):
        mid_pc = after_best.piece_at(mid_sq)
        if not mid_pc or mid_pc.color != enemy:
            continue
        ray = chess.SquareSet(chess.ray(from_sq, mid_sq))
        squares = list(ray)
        if mid_sq not in squares:
            continue
        i = squares.index(mid_sq)
        for behind_sq in squares[i+1:]:
            behind_pc = after_best.piece_at(behind_sq)
            if behind_pc is None:
                continue
            if behind_pc.color == enemy:
                if behind_pc.piece_type == chess.KING:
                    return True
                if PIECE_VALUE.get(behind_pc.piece_type, 0) > PIECE_VALUE.get(mid_pc.piece_type, 0):
                    return True
            break
    return False

def is_discovered_attack(before: chess.Board, after_best: chess.Board, mover: chess.Color) -> bool:
    enemy = not mover
    def slider_attacks(b: chess.Board):
        attacked = set()
        for sq, pc in b.piece_map().items():
            if pc.color == mover and pc.piece_type in (chess.BISHOP, chess.ROOK, chess.QUEEN):
                attacked |= set(b.attacks(sq))
        return attacked
    new = slider_attacks(after_best) - slider_attacks(before)
    if not new:
        return False
    ksq = after_best.king(enemy)
    if ksq in new:
        return True
    for sq in new:
        pc = after_best.piece_at(sq)
        if pc and pc.color == enemy and PIECE_VALUE.get(pc.piece_type, 0) >= 3:
            return True
    return False

def is_hanging_piece(before: chess.Board, mover: chess.Color, best_move: chess.Move) -> bool:
    # more permissive than v5: if best move captures a minor+ AND the captured piece
    # was attacked more times than defended at that square -> "hanging"
    if not before.is_capture(best_move):
        return False
    captured = before.piece_at(best_move.to_square)
    if not captured or PIECE_VALUE.get(captured.piece_type, 0) < 3:
        return False
    attackers = len(before.attackers(mover, best_move.to_square))
    defenders = len(before.attackers(not mover, best_move.to_square))
    return attackers > defenders

def is_capture_defender(before: chess.Board, mover: chess.Color, pv_moves: list[chess.Move]) -> bool:
    # PV begins with a capture, and within 3 plies you gain material >=3
    if len(pv_moves) < 3:
        return False
    if not before.is_capture(pv_moves[0]):
        return False
    b = before.copy(stack=False)
    mat0 = material(b, mover) - material(b, not mover)
    for m in pv_moves[:3]:
        if m not in b.legal_moves:
            return False
        b.push(m)
    mat3 = material(b, mover) - material(b, not mover)
    return (mat3 - mat0) >= 3

def is_deflection(before: chess.Board, mover: chess.Color, pv_moves: list[chess.Move]) -> bool:
    # Heuristic: best move captures/attacks a key defender and next ply wins something big.
    if len(pv_moves) < 3:
        return False
    first = pv_moves[0]
    if not before.is_capture(first) and not move_gives_check(before, first):
        return False
    b = before.copy(stack=False)
    mat0 = material(b, mover) - material(b, not mover)
    for m in pv_moves[:3]:
        if m not in b.legal_moves:
            return False
        b.push(m)
    mat3 = material(b, mover) - material(b, not mover)
    return (mat3 - mat0) >= 5  # often queen/rook swings after deflection

def is_attraction(before: chess.Board, mover: chess.Color, pv_moves: list[chess.Move]) -> bool:
    # Heuristic: first move is check and forces king move (only one legal response), leading to mate/material
    if len(pv_moves) < 2:
        return False
    first = pv_moves[0]
    if not move_gives_check(before, first):
        return False
    b = before.copy(stack=False)
    b.push(first)
    # opponent to move: if only 1 legal king response -> attraction-ish
    replies = list(b.legal_moves)
    if len(replies) != 1:
        return False
    # does PV continue with big gain quickly?
    mat0 = material(before, mover) - material(before, not mover)
    for m in pv_moves[1:5]:
        if m not in b.legal_moves:
            break
        b.push(m)
    mat5 = material(b, mover) - material(b, not mover)
    return (mat5 - mat0) >= 3 or b.is_checkmate()

def is_interference(before: chess.Board, mover: chess.Color, pv_moves: list[chess.Move]) -> bool:
    # Heuristic: first move is a quiet block that breaks a line (rook/bishop/queen) between enemy piece and a defended piece/king
    if not pv_moves:
        return False
    first = pv_moves[0]
    if is_capture(before, first) or move_gives_check(before, first):
        return False
    to_sq = first.to_square
    enemy = not mover

    # If to_sq lies on a ray between an enemy slider and its king/queen/rook, call it interference-ish
    enemy_sliders = []
    for sq, pc in before.piece_map().items():
        if pc.color == enemy and pc.piece_type in (chess.BISHOP, chess.ROOK, chess.QUEEN):
            enemy_sliders.append(sq)

    targets = []
    ksq = before.king(enemy)
    if ksq is not None:
        targets.append(ksq)
    for sq, pc in before.piece_map().items():
        if pc.color == enemy and pc.piece_type in (chess.QUEEN, chess.ROOK):
            targets.append(sq)

    for s in enemy_sliders:
        for t in targets:
            r = chess.ray(s, t)
            if r is None:
                continue
            rayset = chess.SquareSet(r)
            if to_sq in rayset:
                return True
    return False

def is_zwischenzug(before: chess.Board, mover: chess.Color, pv_moves: list[chess.Move], prev_opp_move: chess.Move | None) -> bool:
    # Heuristic: opponent just captured something; best reply is NOT the obvious recapture but a check/threat first.
    if prev_opp_move is None:
        return False
    if not before.is_capture(prev_opp_move):
        return False
    if not pv_moves:
        return False
    best = pv_moves[0]
    # if best is a direct recapture on the capture square, not zwischenzug
    if best.to_square == prev_opp_move.to_square and before.is_capture(best):
        return False
    # zwischenzug often starts with check or a bigger capture
    return move_gives_check(before, best) or before.is_capture(best)

def is_quiet_move(before: chess.Board, pv_moves: list[chess.Move]) -> bool:
    if not pv_moves:
        return False
    m = pv_moves[0]
    return (not before.is_capture(m)) and (not move_gives_check(before, m))

def classify_theme(before: chess.Board, mover: chess.Color, pv_moves: list[chess.Move], mate_before: int | None, prev_opp_move: chess.Move | None) -> str:
    # mates first
    if mate_before is not None and mate_before > 0 and mate_before <= MATE_MAX:
        return f"mateIn{mate_before}"

    if not pv_moves:
        # forced label
        return "advancedTactics"

    best = pv_moves[0]
    after_best = before.copy(stack=False)
    if best in after_best.legal_moves:
        after_best.push(best)

    # strong ordering (most “specific” first)
    if is_hanging_piece(before, mover, best):
        return "hangingPiece"
    if is_capture_defender(before, mover, pv_moves):
        return "captureTheDefender"
    if is_fork(after_best, mover, best):
        return "fork"
    if is_pin(after_best, mover):
        return "pin"
    if is_skewer(after_best, mover, best):
        return "skewer"
    if is_discovered_attack(before, after_best, mover):
        return "discoveredAttack"
    if is_deflection(before, mover, pv_moves):
        return "deflection"
    if is_attraction(before, mover, pv_moves):
        return "attraction"
    if is_interference(before, mover, pv_moves):
        return "interference"
    if is_zwischenzug(before, mover, pv_moves, prev_opp_move):
        return "zwischenzug"
    if is_sacrifice(before, mover, pv_moves):
        return "sacrifice"
    if move_gives_check(before, best):
        return "check"
    if is_quiet_move(before, pv_moves):
        return "quietMove"

    # endgame-ish tag if low material
    if material(before, chess.WHITE) + material(before, chess.BLACK) <= 14:
        return "endgameTactic"

    return "advancedTactics"

rows = []
stats = Counter()
games_used = 0
games_skipped = 0

with chess.engine.SimpleEngine.popen_uci(ENGINE_PATH) as engine:
    try:
        engine.configure({"Threads": THREADS, "MultiPV": 1})
    except Exception:
        pass

    with open(PGN_PATH, "r", encoding="utf-8", errors="ignore") as f:
        game_idx = 0
        while True:
            game = chess.pgn.read_game(f)
            if game is None:
                break
            game_idx += 1

            white_name = (game.headers.get("White","") or "").strip().lower()
            black_name = (game.headers.get("Black","") or "").strip().lower()

            if MY_NAME == white_name:
                my_color = chess.WHITE
                opp_name = game.headers.get("Black","")
            elif MY_NAME == black_name:
                my_color = chess.BLACK
                opp_name = game.headers.get("White","")
            else:
                games_skipped += 1
                continue

            games_used += 1
            board = game.board()
            ply = 0
            prev_move = None  # opponent’s last move (from your POV)

            for move in game.mainline_moves():
                ply += 1
                mover = board.turn

                if mover != my_color:
                    board.push(move)
                    prev_move = move
                    continue

                info_before = engine.analyse(board, chess.engine.Limit(time=THINK_TIME))
                score_before = info_before["score"].pov(mover)
                cp_before, mate_before = pov_cp(score_before)
                pv_moves = info_before.get("pv", [])[:8]

                before_copy = board.copy(stack=False)
                board.push(move)

                info_after = engine.analyse(board, chess.engine.Limit(time=THINK_TIME))
                score_after = info_after["score"].pov(mover)
                cp_after, mate_after = pov_cp(score_after)

                drop = 0
                if cp_before is not None and cp_after is not None:
                    drop = cp_before - cp_after

                flagged = False
                if mate_before is not None and mate_before > 0 and mate_before <= MATE_MAX:
                    if mate_after is None or mate_after <= 0 or mate_after > MATE_MAX:
                        flagged = True
                elif cp_before is not None and cp_after is not None and drop >= DROP_CP:
                    flagged = True

                if not flagged:
                    prev_move = move
                    continue

                theme = classify_theme(before_copy, mover, pv_moves, mate_before, prev_move)

                stats[theme] += 1
                rows.append([
                    game_idx,
                    game.headers.get("Date",""),
                    opp_name,
                    "white" if my_color == chess.WHITE else "black",
                    ply,
                    phase(ply),
                    move.uci(),
                    pv_moves[0].uci() if pv_moves else "",
                    int(drop),
                    theme,
                    before_copy.fen()
                ])

                prev_move = move

print("\n=== SUMMARY (v6 - classify ALL, ME ONLY) ===")
print(f"Games used: {games_used} | Games skipped (not yours): {games_skipped}\n")
for k, v in stats.most_common():
    print(f"{k} : {v}")

out = "mistakes_meonly_v6.csv"
with open(out, "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["game_in_file","date","opponent","my_color","ply","phase","your_move","best_move","drop_cp","lichess_theme","fen"])
    w.writerows(rows)

print(f"\nSaved {out}")
print("Open with: libreoffice mistakes_meonly_v6.csv")
