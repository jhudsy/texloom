# Moves model

A TLA+ model of moving a bucket of projects between database groups while relays store changes in it
([DESIGN.md](../../DESIGN.md#projects-across-several-databases), `server/moves.py`, issue 58): one bucket, two groups,
two relays each with its own copy of the map (read again whenever they like, and when a group refuses them),
and a mover that can stop at any step and be run again. The bucket moves there and back.

    uv run python scripts/check_model.py moves        # seconds; needs Java

It checks **NoLostAck**: every acknowledged change is in the group the map names.

| configuration | what it checks | result |
|---|---|---|
| `moves` | the design: three moves, the mover stopping twice at any step | holds |
| `no-fence` | the old group not giving the bucket up | violated: NoLostAck |
| `no-hold` | a store checking the group without holding the bucket until it commits | violated: NoLostAck |
| `no-generations` | a fence alone, lifted when the bucket moves back | violated: NoLostAck |

## What it says about the design

The first design fenced a bucket in the group it left and lifted the fence when it moved back. The model
found the hole (`no-generations`): a relay whose map is two moves old names the group the bucket is moving
back to, and once that group's fence is lifted (with the copy, before the map changes) it stores there while
the map names the other group; if the move then stops and is run again, the copy that replaces that group's
rows loses the change. So each move gives the bucket a new **generation**: the map says which group holds it
and its generation, each group which generation it holds (or -1, given up), and a store is refused unless the
group holds exactly the generation its relay's map names. The new group takes the next generation in the
transaction that commits the copy; no fence is ever lifted.

The other two parts are needed too: without the old group giving the bucket up, a relay whose map is out of
date stores there after the copy (`no-fence`); and the check has to hold the bucket until the store commits,
or the store can land after the mover's last copy (`no-hold`).
