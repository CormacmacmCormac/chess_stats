import chess
import chess.pgn
import chess.engine
import sys
import csv
from collections import Counter

ENGINE_PATH = sys.argv[1]
PGN_PATH    = sys.argv[2]
MY_NAME     = sys.argv[3].strip().lower()
THINK_TIME  = float(sys.argv[4]) if len(sys.argv) > 4 else 0.15
DROP_CP     = int(sys.argv[5]) if len(sys.argv) > 5 else 250
MATE_MAX    = int(sys.argv[6]) if len(sys.argv) > 6 else 3   # only count mate-in <= this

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

def hung_piece_type(after: chess.Board, mover_color: chess.Color) -> str | None:
    enemy = not mover_color
    worst = None
    worst_val = 0
    for sq, pc in after.piece_map().items():
        if pc.color == mover_color and pc.piece_type != chess.KING:
            if after.is_attacked_by(enemy, sq):
                v = PIECE_VALUE.get(pc.piece_type, 0)
                if v > worst_val:
                    worst_val = v
                    worst = pc.piece_type
    if worst is None:
        return None
    if worst == chess.QUEEN: return "hung_queen"
    if worst == chess.ROOK:  return "hung_rook"
    if worst in (chess.BISHOP, chess.KNIGHT): return "hung_minor"
    return "hung_pawn"

def attacks_two_or_more_valuables(board: chess.Board, attacker_sq: chess.Square, attacker_color: chess.Color) -> bool:
    enemy = not attacker_color
    targets = []
    for sq, pc in board.piece_map().items():
        if pc.color == enemy and pc.piece_type != chess.KING:
            if attacker_sq in board.attackers(attacker_color, sq):
                if PIECE_VALUE.get(pc.piece_type, 0) >= 3:
                    targets.append(sq)
    king_sq = board.king(enemy)
    attacks_king = king_sq is not None and attacker_sq in board.attackers(attacker_color, king_sq)
    return (len(set(targets)) >= 2) or (attacks_king and len(set(targets)) >= 1)

def find_pins(board: chess.Board, pinning_color: chess.Color) -> bool:
    enemy = not pinning_color
    for sq, pc in board.piece_map().items():
        if pc.color == enemy and pc.piece_type != chess.KING:
            if board.is_pinned(enemy, sq):
                return True
    return False

def looks_like_skewer(board: chess.Board, mover_color: chess.Color, last_move: chess.Move) -> bool:
    piece = board.piece_at(last_move.to_square)
    if not piece or piece.color != mover_color:
        return False
    if piece.piece_type not in (chess.BISHOP, chess.ROOK, chess.QUEEN):
        return False

    enemy = not mover_color
    from_sq = last_move.to_square
    for mid_sq in board.attacks(from_sq):
        mid_pc = board.piece_at(mid_sq)
        if not mid_pc or mid_pc.color != enemy:
            continue
        ray = chess.SquareSet(chess.ray(from_sq, mid_sq))
        squares = list(ray)
        if mid_sq not in squares:
            continue
        i = squares.index(mid_sq)
        for behind_sq in squares[i+1:]:
            behind_pc = board.piece_at(behind_sq)
            if behind_pc is None:
                continue
            if behind_pc.color == enemy:
                if behind_pc.piece_type == chess.KING:
                    return True
                if PIECE_VALUE.get(behind_pc.piece_type, 0) > PIECE_VALUE.get(mid_pc.piece_type, 0):
                    return True
            break
    return False

def classify_missed_tactic(before: chess.Board, mover_color: chess.Color, best_move: chess.Move) -> str | None:
    b = before.copy(stack=False)
    b.push(best_move)

    # fork
    if attacks_two_or_more_valuables(b, best_move.to_square, mover_color):
        return "missed_fork"
    # pin
    if find_pins(b, mover_color):
        return "missed_pin"
    # skewer
    if looks_like_skewer(b, mover_color, best_move):
        return "missed_skewer"
    return None

rows = []
stats = Counter()
games_used = 0
games_skipped = 0

with chess.engine.SimpleEngine.popen_uci(ENGINE_PATH) as engine:
    try:
        engine.configure({"Threads": 16})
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

            for move in game.mainline_moves():
                ply += 1
                mover = board.turn

                if mover != my_color:
                    board.push(move)
                    continue

                info_before = engine.analyse(board, chess.engine.Limit(time=THINK_TIME))
                score_before = info_before["score"].pov(mover)
                cp_before, mate_before = pov_cp(score_before)

                best_move = None
                if info_before.get("pv"):
                    best_move = info_before["pv"][0]

                before_copy = board.copy(stack=False)
                board.push(move)

                info_after = engine.analyse(board, chess.engine.Limit(time=THINK_TIME))
                score_after = info_after["score"].pov(mover)
                cp_after, mate_after = pov_cp(score_after)

                cat = None
                drop = 0

                # Centipawn drop if available
                if cp_before is not None and cp_after is not None:
                    drop = cp_before - cp_after

                # SANE missed mate: only count SHORT mates (<=MATE_MAX) and only if you actually blew it
                if mate_before is not None and mate_before > 0 and mate_before <= MATE_MAX:
                    # If after move you no longer have a mate within MATE_MAX, count it
                    bad_after = (mate_after is None) or (mate_after <= 0) or (mate_after > MATE_MAX)
                    if bad_after:
                        cat = f"missed_mate_in_{mate_before}"
                        drop = 10000

                # Otherwise, big blunder classification
                if cat is None:
                    # If we didn't get a cp score (mate lines), still allow big blunder via hanging piece
                    if (cp_before is None or cp_after is None):
                        hp = hung_piece_type(board, mover)
                        if hp and hp != "hung_pawn":
                            cat = hp
                            drop = 10000
                    else:
                        if drop >= DROP_CP:
                            hp = hung_piece_type(board, mover)
                            if hp and hp != "hung_pawn":
                                cat = hp
                            else:
                                if best_move:
                                    try:
                                        tact = classify_missed_tactic(before_copy, mover, best_move)
                                        if tact:
                                            cat = tact
                                    except Exception:
                                        pass
                                if cat is None:
                                    cat = "big_blunder_other"

                if cat is not None:
                    stats[cat] += 1
                    rows.append([
                        game_idx,
                        game.headers.get("Date",""),
                        opp_name,
                        "white" if my_color == chess.WHITE else "black",
                        ply,
                        phase(ply),
                        move.uci(),
                        best_move.uci() if best_move else "",
                        int(drop),
                        cat,
                        before_copy.fen()
                    ])

print("\n=== SUMMARY (v4 - ME ONLY, sane mates) ===")
print(f"Games used: {games_used} | Games skipped (not yours): {games_skipped}\n")
for k, v in stats.most_common():
    print(f"{k} : {v}")

out = "mistakes_meonly_v4.csv"
with open(out, "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["game_in_file","date","opponent","my_color","ply","phase","your_move","best_move","drop_cp","category","fen"])
    w.writerows(rows)

print(f"\nSaved {out}")
print("Open with: libreoffice mistakes_meonly_v4.csv")
