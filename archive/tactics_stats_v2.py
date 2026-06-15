import chess
import chess.pgn
import chess.engine
import sys
import csv
from collections import Counter

ENGINE_PATH = sys.argv[1]
PGN_PATH    = sys.argv[2]
SIDE        = sys.argv[3].lower()          # white / black / both
THINK_TIME  = float(sys.argv[4]) if len(sys.argv) > 4 else 0.08
DROP_CP     = int(sys.argv[5]) if len(sys.argv) > 5 else 250  # centipawn threshold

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
    # returns (cp, mate) from POV score
    if score.is_mate():
        return None, score.mate()
    return score.score(), None

def attacks_two_or_more_valuables(board: chess.Board, attacker_sq: chess.Square, attacker_color: chess.Color) -> bool:
    targets = []
    for sq, pc in board.piece_map().items():
        if pc.color != attacker_color and pc.piece_type != chess.KING:
            if board.is_attacked_by(attacker_color, sq) and attacker_sq in board.attackers(attacker_color, sq):
                # count only "valuable" targets (minor+)
                if PIECE_VALUE.get(pc.piece_type, 0) >= 3:
                    targets.append(sq)
    # fork if attacks 2+ valuable pieces OR king + valuable (king isn't in map check above)
    king_sq = board.king(not attacker_color)
    attacks_king = king_sq is not None and attacker_sq in board.attackers(attacker_color, king_sq)
    return (len(set(targets)) >= 2) or (attacks_king and len(set(targets)) >= 1)

def find_pins(board: chess.Board, pinning_color: chess.Color) -> bool:
    # any enemy piece pinned to its king?
    enemy = not pinning_color
    for sq, pc in board.piece_map().items():
        if pc.color == enemy and pc.piece_type != chess.KING:
            if board.is_pinned(enemy, sq):
                return True
    return False

def is_discovered_attack(before: chess.Board, after: chess.Board, mover_color: chess.Color, move: chess.Move) -> bool:
    # if moving piece away revealed a new attack by our slider on an enemy valuable piece/king
    enemy = not mover_color
    # squares that could now be attacked by our rook/bishop/queen after move
    # heuristic: compare attack sets of our sliders before/after
    def slider_attacks(b: chess.Board):
        attacked = set()
        for sq, pc in b.piece_map().items():
            if pc.color == mover_color and pc.piece_type in (chess.BISHOP, chess.ROOK, chess.QUEEN):
                attacked |= b.attacks(sq)
        return attacked

    att_before = slider_attacks(before)
    att_after  = slider_attacks(after)

    new_squares = att_after - att_before
    if not new_squares:
        return False

    # If any newly attacked square contains an enemy valuable piece or is king square => discovered attack
    king_sq = after.king(enemy)
    if king_sq in new_squares:
        return True
    for sq in new_squares:
        pc = after.piece_at(sq)
        if pc and pc.color == enemy and PIECE_VALUE.get(pc.piece_type, 0) >= 3:
            return True
    return False

def looks_like_skewer(board: chess.Board, mover_color: chess.Color, last_move: chess.Move) -> bool:
    # heuristic: move by a slider that lines up king behind a piece or queen/rook behind a piece
    # Not perfect, but catches many.
    piece = board.piece_at(last_move.to_square)
    if not piece or piece.color != mover_color:
        return False
    if piece.piece_type not in (chess.BISHOP, chess.ROOK, chess.QUEEN):
        return False

    enemy = not mover_color
    # check rays from slider square
    for direction in chess.SQUARES:  # dummy to use ray helpers? we'll do simple: examine all attacked squares with xray idea
        pass

    # simpler: if slider attacks an enemy piece, and behind that piece on same line is a more valuable enemy piece or king
    from_sq = last_move.to_square
    attacked = list(board.attacks(from_sq))
    for mid_sq in attacked:
        mid_pc = board.piece_at(mid_sq)
        if not mid_pc or mid_pc.color != enemy:
            continue
        # only consider mid piece as "blocker"
        # check line squares beyond mid_sq in direction from from_sq to mid_sq
        ray = chess.SquareSet(chess.ray(from_sq, mid_sq))
        # ray includes from_sq..mid_sq.. further; we want squares after mid_sq
        squares = list(ray)
        if mid_sq not in squares:
            continue
        i = squares.index(mid_sq)
        for behind_sq in squares[i+1:]:
            behind_pc = board.piece_at(behind_sq)
            if behind_pc is None:
                continue
            if behind_pc.color == enemy:
                # king or more valuable than blocker => skewer-ish
                if behind_pc.piece_type == chess.KING:
                    return True
                if PIECE_VALUE.get(behind_pc.piece_type, 0) > PIECE_VALUE.get(mid_pc.piece_type, 0):
                    return True
            break  # first piece behind decides
    return False

def hung_piece_type(after: chess.Board, mover_color: chess.Color) -> str | None:
    # find any of mover's pieces en prise (attacked by enemy). We'll label by biggest value en prise.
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

def classify_missed_tactic(before: chess.Board, mover_color: chess.Color, best_move: chess.Move, best_after: chess.Board) -> str | None:
    # Categorize based on best move motif
    moved_piece = best_after.piece_at(best_move.to_square)
    if moved_piece:
        if attacks_two_or_more_valuables(best_after, best_move.to_square, mover_color):
            return "missed_fork"

    if find_pins(best_after, mover_color):
        return "missed_pin"

    if looks_like_skewer(best_after, mover_color, best_move):
        return "missed_skewer"

    if is_discovered_attack(before, best_after, mover_color, best_move):
        return "missed_discovered_attack"

    return None

def side_filter(mover: chess.Color) -> bool:
    if SIDE == "both": return True
    if SIDE == "white": return mover == chess.WHITE
    if SIDE == "black": return mover == chess.BLACK
    return True

rows = []
stats = Counter()

with chess.engine.SimpleEngine.popen_uci(ENGINE_PATH) as engine:
    try:
        engine.configure({"Threads": 4})
    except Exception:
        pass

    with open(PGN_PATH, "r", encoding="utf-8", errors="ignore") as f:
        game_idx = 0
        while True:
            game = chess.pgn.read_game(f)
            if game is None:
                break
            game_idx += 1
            board = game.board()
            ply = 0

            for move in game.mainline_moves():
                ply += 1
                mover = board.turn

                if not side_filter(mover):
                    board.push(move)
                    continue

                info_before = engine.analyse(board, chess.engine.Limit(time=THINK_TIME))
                score_before = info_before["score"].pov(mover)
                cp_before, mate_before = pov_cp(score_before)

                best_move = None
                if "pv" in info_before and info_before["pv"]:
                    best_move = info_before["pv"][0]

                before_copy = board.copy(stack=False)
                board.push(move)

                info_after = engine.analyse(board, chess.engine.Limit(time=THINK_TIME))
                score_after = info_after["score"].pov(mover)
                cp_after, mate_after = pov_cp(score_after)

                cat = None
                drop = 0

                # Missed mate categories (only when you had a forced mate and lost it)
                if mate_before is not None and mate_before > 0:
                    if mate_before <= 1:
                        cat = "missed_mate_in_1"
                    elif mate_before <= 2:
                        cat = "missed_mate_in_2"
                    elif mate_before <= 3:
                        cat = "missed_mate_in_3"
                    else:
                        cat = "missed_mate"
                    drop = 10000

                # Otherwise use eval drop
                if cat is None and cp_before is not None and cp_after is not None:
                    drop = cp_before - cp_after
                    if drop >= DROP_CP:
                        # First check if your move hung something valuable
                        hp = hung_piece_type(board, mover)
                        if hp and hp != "hung_pawn":
                            cat = hp
                        else:
                            # Try to categorize what you missed by looking at best move
                            if best_move:
                                best_board = before_copy.copy(stack=False)
                                try:
                                    best_board.push(best_move)
                                    tact = classify_missed_tactic(before_copy, mover, best_move, best_board)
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
                        ply,
                        "white" if mover == chess.WHITE else "black",
                        phase(ply),
                        move.uci(),
                        best_move.uci() if best_move else "",
                        int(drop),
                        before_copy.fen()
                    ])

# Print summary
print("\n=== SUMMARY (v2) ===")
for k, v in stats.most_common():
    print(f"{k} : {v}")

# Save CSV
out = "mistakes_v2.csv"
with open(out, "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["game","ply","side","phase","your_move","best_move","drop_cp","fen"])
    w.writerows(rows)

print(f"\nSaved {out}")
print("\nTip: open it with: libreoffice mistakes_v2.csv")
