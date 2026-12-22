// One puzzle on the signed-out home page: Morphy's finish, the same game the
// panel above replays. It is fixed, so it needs no account and no server.
const { announce, choosePromotion, dests, isPromotion, play, readMove } = window.ChessMax;

const START = "4kb1r/p2n1ppp/4q3/4p1B1/4P3/1Q6/PPP2PPP/2KR4 w k - 1 16";
const LINE = ["b3b8", "d7b8", "d1d8"];

const el = (id) => document.getElementById(id);
const status = el("hmTryStatus");
let chess;
let board;
let found;

function draw(lastMove) {
  const done = found === LINE.length;
  board.set({
    fen: chess.fen(), lastMove, turnColor: chess.turn() === "w" ? "white" : "black",
    check: chess.in_check(),
    movable: { color: done || chess.turn() === "b" ? undefined : "white", dests: dests(chess) },
  });
}

function say(text) {
  status.textContent = text;
  announce(text);
}

async function answer(uci) {
  if (found >= LINE.length || chess.turn() !== "w") return;
  if (uci !== LINE[found]) {
    const wrong = new window.Chess(chess.fen());
    say(`${play(wrong, uci).san} lets Black off. Look for a check that cannot be ignored.`);
    draw();
    return;
  }
  play(chess, uci);
  found += 1;
  draw([uci.slice(0, 2), uci.slice(2, 4)]);
  if (found === LINE.length) {
    say("Checkmate. Morphy gave the queen to pull the knight away from d8.");
    el("hmTryMore").classList.remove("hidden");
    return;
  }
  say("Yes. Black must take the queen. Now finish it.");
  await new Promise((resolve) => { setTimeout(resolve, 500); });
  const reply = LINE[found];
  play(chess, reply);
  found += 1;
  draw([reply.slice(0, 2), reply.slice(2, 4)]);
}

function restart() {
  chess = new window.Chess(START);
  found = 0;
  el("hmTryMore").classList.add("hidden");
  status.textContent = "White to move and mate in two.";
  draw();
}

board = window.Chessground(el("hmTryBoard"), {
  fen: START, coordinates: true, animation: { duration: 180 }, drawable: { enabled: false },
  movable: {
    free: false,
    events: {
      after: async (from, to) => {
        if (!isPromotion(chess, from, to)) { void answer(from + to); return; }
        const piece = await choosePromotion(el("hmTryBoard"), { color: "white", square: to });
        if (piece) void answer(from + to + piece); else draw();
      },
    },
  },
});
el("hmTryForm").addEventListener("submit", (event) => {
  event.preventDefault();
  const input = el("hmTryMove");
  const uci = readMove(chess, input.value);
  input.value = "";
  if (uci) void answer(uci); else say("That is not a legal move here.");
});
el("hmTryRestart").addEventListener("click", restart);
restart();
