/-  OPAL heartbeats script (self-contained, elab-heartbeats spec section 2).
    lake env lean --run opal_heartbeats.lean <module name> <source path> <out.json> [leanOptionsJson]
    Re-elaborates a single module (dependencies come from existing oleans) and,
    with Elab.async false, diffs IO.getNumHeartbeats per command, charging the
    declarations newly added by each command.
    Counting starts after the imports finish: the measure is the command
    elaboration workload of this repository.

    leanOptionsJson (optional, default "{}"): a JSON object of the lakefile.toml
    [leanOptions] (parsed on the Python side by leanopts.py), written into
    Options before processHeader / Command.mkState. It has to go through this
    parameter channel: `lake env` does not apply leanOptions, and `lean -D` in
    --run mode only affects the elaboration of this script itself and never
    reaches the module under test (for example, a missing
    maxSynthPendingDepth=3 makes rcases/simp fail on some projects).

    Targets Lean toolchain v4.32.0-rc1: semantics follow the spec, signatures are
    adjusted to the current core API (see the NOTE comments).

    Risk points verified (spec section 5):
    · Elab.async: in v4.32 CoreM.lean, `register_builtin_option Elab.async : Bool`
      has defValue=false and is overridden to true only by cmdline/server. This
      script drives Frontend directly, so the default is already false; it is
      additionally locked with an explicit setBool as redundancy against future
      default drift. async would move proof bodies to other threads, and
      heartbeats are a thread-local count (IO.getNumHeartbeats reads a
      thread-local), so async necessarily undercounts: it must be false.
    · New declaration detection: env.constants is an SMap, with map₁ = imported
      constants and map₂ = constants added by this module. New names are taken as
      the map₂ difference before/after each command (SMap.foldStage2 scans only
      map₂, filtered by SMap.contains on the earlier state); the script does not
      rely on PHashMap iteration order (PHashMap.toList is not insertion order, so
      "take the tail" is unreliable). The difference method is order independent,
      and since the same elaboration gives the same PHashMap tree, the foldStage2
      order is deterministic across runs and the output is byte-stable.
    · Error collection: in v4.32 elabCommandTopLevel resets commandState.messages
      at the start of every command (diagnostics are reported per command through
      the Language/Snapshot infrastructure, see the aggregation in
      IO.processCommandsIncrementally); reading messages only once after the loop
      would lose all errors except those of the last command, so they must be
      collected per command, in both the parse and elab phases (see processOne). -/
import Lean

open Lean Elab

/-- leanOptions JSON object -> Options, written directly. Unregistered/unknown
    options are silently ignored by the consumer, which naturally covers the
    `weak.` prefix semantics (the prefix is already stripped on the Python side).
    Numbers prefer Nat (a registered Nat option reads DataValue.ofNat through
    getNat, and storing an Int would be unreadable); only negative numbers become
    Int. A non-scalar/non-integer value means the Python-side filter failed in its
    duty, so fail loudly.
    NOTE: in v4.32 Options is a structure (not a KVMap alias), so writes go through
    the generic `Options.set` (KVMap.Value instance fixed); the Json.obj payload is
    Std.TreeMap.Raw String Json (not the old RBNode), iterated with
    TreeMap.Raw.foldl, in key order = compare order, deterministic across runs. -/
def optionsOfJson (init : Options) (j : Json) : Except String Options := do
  let obj ← j.getObj?
  obj.foldl (fun acc k v => do
      let o ← acc
      let name := k.toName
      match v with
      | .bool b => pure (o.set name b)
      | .str s  => pure (o.set name s)
      | .num _  =>
        match v.getNat? with
        | .ok n => pure (o.set name n)
        | .error _ =>
          match v.getInt? with
          | .ok i => pure (o.set name i)
          | .error _ => throw s!"leanOptions {k} is a non-integer number: {v.compress}"
      | _ => throw s!"leanOptions {k} is not a scalar: {v.compress}")
    (pure init)

def isCountable (n : Name) : Bool :=
  -- Aligned with the filter of the opal_metrics.lean census fold (see the census
  -- there): strip the private prefix before judging internal. In v4.32 the first
  -- component of a private name is `_private`, so calling isInternal directly would
  -- misjudge every private declaration as internal and sink it into misc, while the
  -- census does include them. The accounting key still uses the original mangled
  -- name (including the module name), consistent with the census key.
  !((privateToUserName? n).getD n).isInternal

/-- Replicates the body of `Frontend.processCommand` (v4.32
    Lean/Elab/Frontend.lean); the only difference is message capture: parse
    messages and elab messages are taken out and returned with the result so the
    caller can accumulate them across commands. The per-command reset of
    elabCommandTopLevel would wash the previous command's messages out of
    commandState.messages (parse errors are swallowed by the same reset, hence an
    empty log is passed to parseCommand and its messages are captured separately).
    The original's profileit wrapper and the commands array bookkeeping are
    omitted (this script does not consume them). -/
def processOne : Frontend.FrontendM (Bool × MessageLog) := do
  Frontend.updateCmdPos
  let cmdState ← Frontend.getCommandState
  let ictx ← Frontend.getInputContext
  let pstate ← Frontend.getParserState
  let scope := cmdState.scopes.head!
  let pmctx : Parser.ParserModuleContext :=
    { env := cmdState.env, options := scope.opts,
      currNamespace := scope.currNamespace, openDecls := scope.openDecls }
  let (cmd, ps, parseMsgs) := Parser.parseCommand ictx pmctx pstate {}
  Frontend.setParserState ps
  -- Faithful replica of core's write; its effect is overwritten by the
  -- per-command reset of elabCommandTopLevel (do not delete it as redundant);
  -- this is exactly why parse messages do not stay in the state after elab, and
  -- the return value has to join the two parts parseMsgs ++ elabMsgs.
  Frontend.setMessages parseMsgs
  Frontend.elabCommandAtFrontend cmd
  let elabMsgs := (← Frontend.getCommandState).messages
  return (Parser.isTerminalCommand cmd, parseMsgs ++ elabMsgs)

unsafe def main (args : List String) : IO UInt32 := do
  let modName :: srcPath :: outPath :: rest := args
    | IO.eprintln "usage: opal_heartbeats.lean <module> <src.lean> <out.json> [leanOptionsJson]"
      return 2
  let some leanOptsJson := (match rest with
      | [] => some "{}" | [j] => some j | _ => none)
    | IO.eprintln "usage: opal_heartbeats.lean <module> <src.lean> <out.json> [leanOptionsJson]"
      return 2
  let lakeOpts ← match Json.parse leanOptsJson >>= optionsOfJson {} with
    | .ok o => pure o
    | .error e => do
        IO.eprintln s!"failed to parse the leanOptions argument: {e}"
        return 2
  -- Stale-artifact convention (aligned with the unlink at the start of the Python
  -- CLI layer src/opal/metrics/cli.py; opal_metrics.lean itself has no such step):
  -- no failure exit may leave behind an out.json that downstream could consume, so
  -- delete the old file first and write only at the very end of the success path.
  if ← System.FilePath.pathExists outPath then
    IO.FS.removeFile outPath
  let src ← IO.FS.readFile srcPath
  initSearchPath (← findSysroot)
  enableInitializersExecution
  let inputCtx := Parser.mkInputContext src srcPath
  let (header, parserState, msgs) ← Parser.parseHeader inputCtx
  -- NOTE: inject the lakefile options first, then lock Elab.async false: heartbeats
  --       are a thread-local count and async would undercount; this order guarantees
  --       that even if the lakefile sets Elab.async it is overridden.
  let opts : Options := lakeOpts.setBool `Elab.async false
  -- NOTE: v4.32 processHeader (header opts messages inputCtx trustLevel …);
  --       importModules goes with loadExts:=true (reads extensions such as deprecated/tactic).
  let (env, msgs) ← processHeader header opts msgs inputCtx (trustLevel := 0)
  if msgs.hasErrors then
    IO.eprintln s!"header processing failed: {modName}"
    for m in msgs.toList do IO.eprintln (← m.toString)
    return 2
  let env := env.setMainModule modName.toName
  let cmdState := Command.mkState env msgs opts
  let ctx : Frontend.Context := { inputCtx }
  let mut frontendState : Frontend.State :=
    { commandState := cmdState, parserState, cmdPos := parserState.pos }
  let mut declHb : Array (Name × Nat) := #[]
  let mut accMsgs : MessageLog := {}
  let mut misc : Nat := 0
  let mut total : Nat := 0
  let mut done := false
  while !done do
    let envBefore := frontendState.commandState.env
    let before ← IO.getNumHeartbeats
    -- NOTE: FrontendM = ReaderT Context (StateRefT State IO), run layer by layer.
    let ((d, cmdMsgs), st') ← (processOne.run ctx).run frontendState
    let after ← IO.getNumHeartbeats
    done := d
    frontendState := st'
    accMsgs := accMsgs ++ cmdMsgs
    let delta := after - before
    total := total + delta
    -- Declarations of this repository added by this command = the map₂ difference
    -- (map₂ names absent from envBefore).
    -- NOTE: scanning all of map₂ per command makes the whole module O(D²) (D = number
    -- of declarations in the module). Without a reliable insertion-order guarantee
    -- this is the directly correct solution (core exposes no incremental cursor);
    -- contains is a hash lookup with a small constant, so it only needs a second look
    -- for pathologically huge modules (thousands of decls).
    let envAfter := frontendState.commandState.env
    let newNames : Array Name := envAfter.constants.foldStage2
      (fun acc n _ => if envBefore.constants.contains n then acc else acc.push n)
      #[]
    let countable := newNames.filter isCountable
    if countable.isEmpty then
      misc := misc + delta
    else
      -- A command producing several declarations (e.g. inductive + constructors): charge
      -- the full amount to the first countable declaration and record 0 as a
      -- placeholder for the rest, avoiding unprincipled apportioning; conserving the
      -- total takes priority.
      declHb := declHb.push (countable[0]!, delta)
      for n in countable[1:] do declHb := declHb.push (n, 0)
  -- Safety net: no snapshot task should be produced under Elab.async false, but if
  -- there is one, collect its diagnostics too (diagnostics reported asynchronously
  -- exist only in the snapshot tree and do not land in commandState.messages).
  for t in frontendState.commandState.snapshotTasks do
    for snap in t.task.get.getAll do
      accMsgs := accMsgs ++ snap.diagnostics.msgLog
  -- An elaboration error = environment mismatch / script bug (the source itself compiles under lake build), fail loudly.
  if accMsgs.hasErrors then
    IO.eprintln s!"elaborate failed: {modName}"
    for m in accMsgs.toList do
      IO.eprintln (← m.toString)
    return 2
  let declsJson := Json.mkObj (declHb.toList.map fun (n, h) => (n.toString, Json.num h))
  let out := Json.mkObj [
    ("module", Json.str modName), ("total", Json.num total),
    ("misc", Json.num misc), ("decls", declsJson)]
  IO.FS.writeFile outPath out.pretty
  IO.println s!"opal_heartbeats: {modName} total={total} decls={declHb.size}"
  return 0
