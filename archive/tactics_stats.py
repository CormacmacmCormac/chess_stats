import chess
import chess.pgn
import chess.engine
import sys
import csv

ENGINE = sys.argv[1]
PGN = sys.argv[2]
SIDE = sys.argv[3]
TIME = float(sys.argv[4]) if len(sys.argv)>4 else 0.05

def phase(p):
    if p<20: return "opening"
    if p<60: return "middlegame"
    return "endgame"

engine = chess.engine.SimpleEngine.popen_uci(ENGINE)

stats={"hung_piece":0,"missed_mate":0,"big_blunder":0}
rows=[]

with open(PGN) as f:
    g=0
    while True:
        game = chess.pgn.read_game(f)
        if not game: break
        g+=1
        board=game.board()
        ply=0

        for move in game.mainline_moves():
            ply+=1
            mover=board.turn

            if SIDE!="both":
                if SIDE=="white" and mover!=chess.WHITE:
                    board.push(move); continue
                if SIDE=="black" and mover!=chess.BLACK:
                    board.push(move); continue

            a1=engine.analyse(board,chess.engine.Limit(time=TIME))
            s1=a1["score"].pov(mover)

            before=board.copy()
            board.push(move)

            a2=engine.analyse(board,chess.engine.Limit(time=TIME))
            s2=a2["score"].pov(mover)

            cat=None

            if s1.is_mate() and not s2.is_mate():
                cat="missed_mate"

            if not cat and s1.score() and s2.score():
                drop=s1.score()-s2.score()
                if drop>300:
                    for sq,p in board.piece_map().items():
                        if p.color==mover and p.piece_type!=chess.PAWN:
                            if board.is_attacked_by(not mover,sq):
                                cat="hung_piece"
                                break
                    if not cat:
                        cat="big_blunder"

            if cat:
                stats[cat]+=1
                rows.append([g,ply,cat,phase(ply),move.uci()])

engine.quit()

print("\n=== SUMMARY ===")
for k,v in stats.items():
    print(k,":",v)

with open("mistakes.csv","w") as f:
    w=csv.writer(f)
    w.writerow(["game","ply","category","phase","move"])
    w.writerows(rows)

print("\nSaved mistakes.csv")
