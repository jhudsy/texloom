---------------------------- MODULE Moves ----------------------------
(* Moving a bucket of projects between database groups while relays store changes in it (issue 58,
   server/moves.py; DESIGN.md, "Projects across several databases"). One bucket, two groups, relays
   each with their own copy of the map (read again whenever they like, and when a group refuses them),
   and a mover that copies, holds the bucket alone, copies what changed, gives it to the new group,
   fences it in the old one, changes the map and removes the old group's rows. The mover can stop at
   any step and be run again.

   Each move gives the bucket a new generation. The map says which group holds it and its generation;
   each group says which generation of it it holds (none: the first, 0; fenced: -1). A store is refused
   unless the group holds the generation the relay's map names.

   NoLostAck: every acknowledged change is in the group the map names. *)
EXTENDS Naturals, Integers, FiniteSets, TLC

CONSTANTS Relays, Changes, Groups, MaxMoves, MaxStops,
          Fence,        \* the old group refuses the bucket once moved
          HoldShared,   \* a store holds the bucket shared from its check to its commit
          Generations   \* the check is of the generation (FALSE: only of a fence, lifted when it moves back)

VARIABLES rows,      \* group -> the changes stored there
          held,      \* group -> the generation of the bucket it holds (-1: fenced)
          map,       \* the shared database's map: [g: the group holding the bucket, n: its generation]
          seen,      \* relay -> the map as it last read it
          w,         \* relay -> its store under way: [c, g] or None
          sharers,   \* relays holding the bucket shared (in the group they store in)
          alone,     \* the group in which the mover holds the bucket alone, or "none"
          mv,        \* the mover: [pc, src, dst]
          acked, moves, stops

vars == <<rows, held, map, seen, w, sharers, alone, mv, acked, moves, stops>>
None == [c |-> "none", g |-> "none"]
Other(g) == CHOOSE h \in Groups : h # g
First == CHOOSE g \in Groups : TRUE

TypeOK == /\ map.g \in Groups /\ alone \in Groups \cup {"none"} /\ acked \subseteq Changes
          /\ mv.pc \in {"idle", "copied", "locked", "final", "fenced", "mapped"}

Init == /\ rows = [g \in Groups |-> {}] /\ held = [g \in Groups |-> 0]
        /\ map = [g |-> First, n |-> 0] /\ seen = [r \in Relays |-> map]
        /\ w = [r \in Relays |-> None] /\ sharers = {} /\ alone = "none"
        /\ mv = [pc |-> "idle", src |-> First, dst |-> First]
        /\ acked = {} /\ moves = 0 /\ stops = 0

\* Whether group g lets a relay whose map says [g, n] store there.
Lets(g, n) == IF Generations THEN held[g] = n ELSE held[g] # -1

(* --- relays ------------------------------------------------------------------------- *)
\* A relay begins storing a change in the group its map names: holding the bucket shared (it waits while the mover
\* holds it alone) and checking the group holds it. If not: refused (Moved), and it reads the map again.
Begin(r, c) ==
  LET g == seen[r].g IN
  /\ w[r] = None /\ c \notin acked /\ \A s \in Relays : w[s].c # c
  /\ HoldShared => alone # g
  /\ IF ~Lets(g, seen[r].n)
       THEN /\ seen' = [seen EXCEPT ![r] = map] /\ UNCHANGED <<w, sharers>>
       ELSE /\ w' = [w EXCEPT ![r] = [c |-> c, g |-> g]]
            /\ sharers' = IF HoldShared THEN sharers \cup {r} ELSE sharers
            /\ UNCHANGED seen
  /\ UNCHANGED <<rows, held, map, alone, mv, acked, moves, stops>>

\* It stores the change and commits (letting the bucket go), then acknowledges it.
Store(r) ==
  /\ w[r] # None
  /\ rows' = [rows EXCEPT ![w[r].g] = @ \cup {w[r].c}]
  /\ acked' = acked \cup {w[r].c}
  /\ w' = [w EXCEPT ![r] = None] /\ sharers' = sharers \ {r}
  /\ UNCHANGED <<held, map, seen, alone, mv, moves, stops>>

\* A relay reads the map (told it changed, or every MAP_EVERY seconds).
ReadMap(r) == /\ seen[r] # map /\ seen' = [seen EXCEPT ![r] = map]
              /\ UNCHANGED <<rows, held, map, w, sharers, alone, mv, acked, moves, stops>>

(* --- the mover -------------------------------------------------------------------- *)
\* Begin a move to the other group. If the map's group no longer holds the bucket, a move stopped after the fence:
\* the other group has it whole, and only the map is left to change. Otherwise what the other group has of it is
\* replaced by a copy, made while the bucket is in use.
Start == /\ mv.pc = "idle" /\ moves < MaxMoves
         /\ IF ~Lets(map.g, map.n)
              THEN mv' = [pc |-> "fenced", src |-> map.g, dst |-> Other(map.g)] /\ UNCHANGED rows
              ELSE /\ mv' = [pc |-> "copied", src |-> map.g, dst |-> Other(map.g)]
                   /\ rows' = [rows EXCEPT ![Other(map.g)] = rows[map.g]]
         /\ UNCHANGED <<held, map, seen, w, sharers, alone, acked, moves, stops>>

\* Hold the bucket alone in the old group: once every store holding it shared there has committed.
Lock == /\ mv.pc = "copied" /\ \A r \in sharers : w[r].g # mv.src
        /\ alone' = mv.src /\ mv' = [mv EXCEPT !.pc = "locked"]
        /\ UNCHANGED <<rows, held, map, seen, w, sharers, acked, moves, stops>>

\* What changed meanwhile copied, and committed in the new group with the bucket's next generation (with
\* Generations FALSE: its fence, from a move away before, lifted).
Final == /\ mv.pc = "locked"
         /\ rows' = [rows EXCEPT ![mv.dst] = rows[mv.src]]
         /\ held' = [held EXCEPT ![mv.dst] = IF Generations THEN map.n + 1 ELSE 0]
         /\ mv' = [mv EXCEPT !.pc = "final"]
         /\ UNCHANGED <<map, seen, w, sharers, alone, acked, moves, stops>>

\* The fence committed in the old group, which lets the bucket go.
DoFence == /\ mv.pc = "final"
           /\ held' = IF Fence THEN [held EXCEPT ![mv.src] = -1] ELSE held
           /\ alone' = "none" /\ mv' = [mv EXCEPT !.pc = "fenced"]
           /\ UNCHANGED <<rows, map, seen, w, sharers, acked, moves, stops>>

SetMap == /\ mv.pc = "fenced" /\ map' = [g |-> mv.dst, n |-> map.n + 1] /\ mv' = [mv EXCEPT !.pc = "mapped"]
          /\ UNCHANGED <<rows, held, seen, w, sharers, alone, acked, moves, stops>>

\* The old group's rows removed (in the server, CLEAN_AFTER later: only what's read depends on when).
Clean == /\ mv.pc = "mapped" /\ rows' = [rows EXCEPT ![mv.src] = {}]
         /\ mv' = [mv EXCEPT !.pc = "idle"] /\ moves' = moves + 1
         /\ UNCHANGED <<held, map, seen, w, sharers, alone, acked, stops>>

\* The mover stops (its open transactions roll back, letting the bucket go) and is run again later.
Stop == /\ mv.pc \in {"copied", "locked", "final", "fenced", "mapped"} /\ stops < MaxStops
        /\ alone' = "none" /\ mv' = [mv EXCEPT !.pc = "idle"] /\ stops' = stops + 1
        /\ moves' = IF mv.pc = "mapped" THEN moves + 1 ELSE moves
        /\ UNCHANGED <<rows, held, map, seen, w, sharers, acked>>

Next == \/ \E r \in Relays, c \in Changes : Begin(r, c)
        \/ \E r \in Relays : Store(r) \/ ReadMap(r)
        \/ Start \/ Lock \/ Final \/ DoFence \/ SetMap \/ Clean \/ Stop

Spec == Init /\ [][Next]_vars

NoLostAck == acked \subseteq rows[map.g]
Symmetry == Permutations(Relays) \cup Permutations(Changes)
=============================================================================
