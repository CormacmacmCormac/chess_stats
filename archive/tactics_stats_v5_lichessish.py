import chess
import chess.pgn
import chess.engine
import sys
import csv
from collections import Counter

ENGINE_PATH = sys.argv[1]
PGN_PATH    = sys.argv[2]
MY_NAME     = sys.argv[3].strip().lower()

THINK_TIME  = float(sys.argv[4]) if len(sys.argv) > 4 else 0.10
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

def is_hanging_capture(before: chess.Board, mover: chess.Color, best_move: chess.Move) -> bool:
    """
    Lichess 'hangingPiece' vibe: best move is a capture of a piece that is undefended
    or insufficiently defended. We'll approximate:
    - best_move captures a piece worth >= 3
    - destination square (after capture) is not immediately recaptured by equal/higher value piece
    """
    if not before.is_capture(best_move):
        return False
    captured = before.piece_at(best_move.to_square)
    if not captured or PIECE_VALUE.get(captured.piece_type, 0) < 3:
        return False

    b = before.copy(stack=False)
    b.push(best_move)

    # if opponent can capture back that capturing piece with something cheap-ish, it's less "free"
    opp = not mover
    capt_piece = b.piece_at(best_move.to_square)
    if not capt_piece:
        return False

    # Can opponent capture the capturing piece?
    attackers = b.attackers(opp, best_move.to_square)
    if not attackers:
        return True  # literally hanging

    # approximate "insufficiently defended": if captured piece was defended less than attacked
    # We'll compare defenders/attackers on the captured square BEFORE the capture.
    att = len(before.attackers(mover, best_move.to_square))
    deff = len(before.attackers(opp, best_move.to_square))
    # if opponent had more defenders than we had attackers, it wasn't a simple hanging piece
    return att >= deff

def is_capture_defender(before: chess.Board, mover: chess.Color, pv_moves: list[chess.Move]) -> bool:
    """
    Approx for 'captureTheDefender': best line starts with a capture,
    and within next 2 plies we win a more valuable piece because a defender disappeared.
    """
    if len(pv_moves) < 3:
        return False
    first = pv_moves[0]
    if not before.is_capture(first):
        return False

    b = before.copy(stack=False)
    mat0 = material(b, mover) - material(b, not mover)

    # play 3 plies of PV
    for m in pv_moves[:3]:
        if m not in b.legal_moves:
            return False
        b.push(m)

    mat3 = material(b, mover) - material(b, not mover)
    return (mat3 - mat0) >= 3  # gained a minor+ quickly

def is_fork(after_best: chess.Board, mover: chess.Color, best_move: chess.Move) -> bool:
    sq = best_move.to_square
    # count valuable enemy pieces attacked by moved piece
    targets = 0
    for tsq, pc in after_best.piece_map().items():
        if pc.color != mover or pc.piece_type == chess.KING:
            continue
    # enemy pieces:
    for tsq, pc in after_best.piece_map().items():
        if pc.color == (not mover) and pc.piece_type != chess.KING:
            if PIECE_VALUE.get(pc.piece_type, 0) >= 3 and sq in after_best.attackers(mover, tsq):
                targets += 1
    # king attack counts as well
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

def classify_theme(before: chess.Board, mover: chess.Color, pv_moves: list[chess.Move], mate_before: int | None) -> str:
    # mates first (map to lichess-ish labels)
    if mate_before is not None and mate_before > 0 and mate_before <= MATE_MAX:
        return f"mateIn{mate_before}"

    if not pv_moves:
        return "tacticalBlunder"

    best_move = pv_moves[0]
    best_after = before.copy(stack=False)
    if best_move in best_after.legal_moves:
        best_after.push(best_move)
    else:
        return "tacticalBlunder"

    # Lichess-like buckets:
    if is_hanging_capture(before, mover, best_move):
        return "hangingPiece"
    if is_capture_defender(before, mover, pv_moves):
        return "captureTheDefender"
    if is_fork(best_after, mover, best_move):
        return "fork"
    if is_pin(best_after, mover):
        return "pin"
    if is_skewer(best_after, mover, best_move):
        return "skewer"
    if is_discovered_attack(before, best_after, mover):
        return "discoveredAttack"

    return "tacticalBlunder"

rows = []
stats = Counter()
games_used = 0
games_skipped = 0

with chess.engine.SimpleEngine.popen_uci(ENGINE_PATH) as engine:
    try:
        engine.configure({"Threads": THREADS, "MultiPV": 2})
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

                # analyse BEFORE your move
                info_before = engine.analyse(board, chess.engine.Limit(time=THINK_TIME), multipv=2)
                # python-chess returns list when multipv>1
                if isinstance(info_before, list):
                    info_main = info_before[0]
                else:
                    info_main = info_before

                score_before = info_main["score"].pov(mover)
                cp_before, mate_before = pov_cp(score_before)

                pv_moves = info_main.get("pv", [])[:6]  # take a few plies of PV

                before_copy = board.copy(stack=False)
                board.push(move)

                # analyse AFTER your move (for eval drop)
                info_after = engine.analyse(board, chess.engine.Limit(time=THINK_TIME))
                score_after = info_after["score"].pov(mover)
                cp_after, mate_after = pov_cp(score_after)

                # compute drop
                drop = 0
                if cp_before is not None and cp_after is not None:
                    drop = cp_before - cp_after

                # flag only significant mistakes
                flagged = False
                if mate_before is not None and mate_before > 0 and mate_before <= MATE_MAX:
                    # You had a short forced mate; if after you don't, it counts
                    if mate_after is None or mate_after <= 0 or mate_after > MATE_MAX:
                        flagged = True
                elif cp_before is not None and cp_after is not None:
                    if drop >= DROP_CP:
                        flagged = True

                if not flagged:
                    continue

                theme = classify_theme(before_copy, mover, pv_moves, mate_before)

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

print("\n=== SUMMARY (v5 - lichess-ish, ME ONLY) ===")
print(f"Games used: {games_used} | Games skipped (not yours): {games_skipped}\n")
for k, v in stats.most_common():
    print(f"{k} : {v}")

out = "mistakes_meonly_v5.csv"
with open(out, "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["game_in_file","date","opponent","my_color","ply","phase","your_move","best_move","drop_cp","lichess_theme","fen"])
    w.writerows(rows)

print(f"\nSaved {out}")
print("Open with: libreoffice mistakes_meonly_v5.csv")
