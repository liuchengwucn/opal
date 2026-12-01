/-  OPAL metrics script (self-contained, metrics spec section 5).
    lake env lean --run opal_metrics.lean <anchors.json> <out.json> <root1> [root2 ...]
    Read-only environment, no replay. canonHash/canonLevels/declStatus are
    implementations shared with the verification side and are deliberately kept
    character-for-character identical (see the spec for the synchronization
    obligation; mild duplication buys independent evolution of the two scripts).

    Targets Lean toolchain v4.32.0-rc1: semantics follow the spec reference
    implementation, signatures are adjusted to the current core API (see the
    NOTE comments).

    Known residuals (accepted for the MVP):
    · Ordinary declarations whose names start with `_` (`_foo` style) are filtered
      by Name.isInternal and are invisible to census/dupMatches/deprecatedRefs;
      giving a declaration a `_` name is loud, auditable behavior. User private
      declarations are included (see the fold).
    · Putting a self-made @[deprecated] on a local wrapper collapses the
      multiplicity of N use sites × k inner deprecated constants into N+k pairs;
      but the invariant holds: any declaration that transitively reaches a
      deprecated constant keeps >= 1 pair, so use sites cannot be driven to zero,
      and a self-made @[deprecated] triggers a compile warning at every use site
      (loud).
    · The census key of a private declaration is the mangled name (including the
      module name), so moving it across modules reads as remove+add (consumers of
      envside/diff should note this). -/
import Lean

open Lean

-- ===== The following definitions are shared with the verification side, character-for-character identical (see the spec for the synchronization obligation) =====

def biCode : BinderInfo → UInt64
  | .default => 0 | .implicit => 1 | .strictImplicit => 2 | .instImplicit => 3

/-- Alpha-equivalence hash: ignores binder names and erases mdata; universe
    parameters must first be made positional by `canonLevels` and then take part
    through `hash (us : List Level)` / `hash (u : Level)`. -/
partial def canonHash : Expr → UInt64
  | .bvar i          => mixHash 3 (hash i)
  | .fvar f          => mixHash 5 (hash f.name)
  | .mvar m          => mixHash 7 (hash m.name)
  | .sort u          => mixHash 11 (hash u)
  | .const n us      => mixHash 13 (mixHash (hash n) (hash us))
  | .app f a         => mixHash 17 (mixHash (canonHash f) (canonHash a))
  | .lam _ t b bi    => mixHash 19 (mixHash (canonHash t) (mixHash (canonHash b) (biCode bi)))
  | .forallE _ t b bi => mixHash 23 (mixHash (canonHash t) (mixHash (canonHash b) (biCode bi)))
  | .letE _ t v b _  => mixHash 29 (mixHash (canonHash t) (mixHash (canonHash v) (canonHash b)))
  | .lit l           => mixHash 31 (hash l)
  | .mdata _ b       => canonHash b
  | .proj s i b      => mixHash 37 (mixHash (hash s) (mixHash (hash i) (canonHash b)))

/-- Replace universe parameters, in declaration order, by positional names u0, u1, ... -/
def canonLevels (ci : ConstantInfo) (e : Expr) : Expr :=
  let fresh := ci.levelParams.mapIdx fun i _ => Level.param (Name.mkSimple s!"u{i}")
  e.instantiateLevelParams ci.levelParams fresh

def typeHash (ci : ConstantInfo) : UInt64 :=
  canonHash (canonLevels ci ci.type)

def isLocalModule (roots : Array Name) (mod : Name) : Bool :=
  roots.any fun r => r == mod || r.isPrefixOf mod

def moduleOf? (env : Environment) (n : Name) : Option Name := do
  let idx ← env.getModuleIdxFor? n
  return env.header.moduleNames[idx.toNat]!

def declStatus (env : Environment) (roots : Array Name) (n : Name) : String :=
  if !env.contains n then "missing"
  else match moduleOf? env n with
    | some m => if isLocalModule roots m then "local" else "external"
    | none   => "local"   -- defined in the current file (should not occur; default to this repository)

def u64Str (h : UInt64) : Json := Json.str s!"{h}"

-- ===== Deprecated taint propagation =====

/-- The set of deprecated constants reachable from each constant (only non-deprecated
    constants of this repository are expanded; hitting a deprecated constant (local
    or external) records it and stops the walk: nearest-boundary semantics). Taint
    propagates through local wrappers: taint passes through constants of this
    repository, and every user of a wrapper counts one pair. The memo guards against
    cycles; undercounting in mutually recursive SCCs is the same limitation as the
    verification side's usesSorry implementation (acceptable). -/
partial def depReach (env : Environment) (roots : Array Name) :
    Name → StateM (NameMap NameSet) NameSet
  | n => do
    if let some s := (← get).find? n then return s
    modify (·.insert n {})          -- cycle-guard placeholder
    let s ← if Lean.Linter.isDeprecated env n then
        pure (({} : NameSet).insert n)
      else if declStatus env roots n != "local" then
        pure ({} : NameSet)         -- non-deprecated external constants are not walked through
      else match env.find? n with
        | none => pure ({} : NameSet)
        | some ci =>
          -- allowOpaque:=true to see through theorem/opaque proof bodies (a deprecated reference may hide in a proof).
          let used := ci.type.getUsedConstants ++
            (((ci.value? (allowOpaque := true)).map (·.getUsedConstants)).getD #[])
          -- NOTE: in v4.32.0-rc1 the NameSet union is `append` (the `Union` instance is
          --       implemented by it too); there is no `NameSet.union`.
          used.foldlM (fun acc c => do pure (acc.append (← depReach env roots c))) {}
    modify (·.insert n s)
    return s

-- ===== Main metrics flow =====

unsafe def main (args : List String) : IO UInt32 := do
  let anchorsPath :: outPath :: rootArgs := args
    | do IO.eprintln "usage: <anchors.json> <out.json> <rootModule...>"; return 2
  if rootArgs.isEmpty then
    IO.eprintln "at least one root module is required"
    return 2
  let roots := (rootArgs.map (·.toName)).toArray
  -- Read the anchor name list
  let txt ← IO.FS.readFile anchorsPath
  -- Any non-string element fails immediately: guarantees anchorStatus covers every requested anchor.
  let anchorNames ← match Json.parse txt >>= (·.getArr?) >>= (·.mapM (·.getStr?)) with
    | .ok strs => pure <| strs.map (·.toName)
    | .error e => do IO.eprintln s!"failed to parse anchors.json: {e}"; return 2
  -- Load the environment (LEAN_PATH is provided by lake env); loadExts:=true so attribute extensions such as deprecated can be read
  initSearchPath (← findSysroot)
  enableInitializersExecution
  let env ← importModules (roots.map ({ module := · })) {} (trustLevel := 0) (loadExts := true)
  let header := env.header

  -- 1. Import graph (all modules of the environment; the transitive closure is computed on the Python side) + the module table of this repository
  let mut graphPairs : Array (String × Json) := #[]
  let mut localMods : Array Json := #[]
  for i in [0:header.moduleNames.size] do
    let name := header.moduleNames[i]!
    let imps := header.moduleData[i]!.imports.map (·.module.toString)
    -- Order-preserving dedup (the v4.32 module system produces a duplicate entry for `Init`; the interface does not leak that noise)
    let mut uniq : Array String := #[]
    for imp in imps do
      if !uniq.contains imp then
        uniq := uniq.push imp
    graphPairs := graphPairs.push (name.toString, Json.arr (uniq.map Json.str))
    if isLocalModule roots name then
      localMods := localMods.push (Json.str name.toString)

  -- 2. One fold: census (all non-internal declarations of this repository, name→typeHash) +
  --    an index of external theorem statement hashes (dup matching is done in
  --    memory and the index is not persisted)
  let (censusArr, extIndex) :=
    env.constants.fold
      (init := ((#[] : Array (Name × UInt64)),
                ({} : Std.HashMap UInt64 (Array Name))))
      fun (census, ext) n ci =>
        -- NOTE: user private declarations (`private def foo` → `_private.….foo`) are
        --       included in the census (the key uses the original mangled name to stay
        --       deterministic); the internal check is done on the name with the private
        --       prefix stripped, and compiler auxiliary items under a private name
        --       (`._proof_1`/`._unsafe_rec` etc.) are skipped like any other internal name.
        if ((privateToUserName? n).getD n).isInternal then (census, ext)
        else if declStatus env roots n == "local" then
          (census.push (n, typeHash ci), ext)
        else if ci matches .thmInfo _ then
          let h := typeHash ci
          (census, ext.insert h ((ext.getD h #[]).push n))
        else (census, ext)

  -- 3. dup matching: the type alpha-hash of a declaration of this repository (any kind,
  --    including proofs given in def form, to prevent a theorem→def switch from
  --    erasing the match) collides with an external theorem statement
  let mut dupPairs : Array (String × Json) := #[]
  for (n, h) in censusArr do
    if let some names := extIndex[h]? then
      dupPairs := dupPairs.push
        (n.toString, Json.arr (names.map (Json.str ·.toString)))

  -- 4. deprecated references: deduplicated pairs (declaration of this repository,
  --    reachable deprecated constant). Taint is propagated from direct references
  --    through depReach (taint is not lost through local wrappers); a declaration
  --    being deprecated itself does not count against itself (a wrapper that
  --    references an inner deprecated constant still counts).
  let mut depPairs : Array Json := #[]
  let mut depMemo : NameMap NameSet := {}
  for (n, _) in censusArr do
    let some ci := env.find? n | continue
    -- allowOpaque:=true to see through theorem/opaque proof bodies (a deprecated reference may hide in a proof).
    let used := ci.type.getUsedConstants ++
      (((ci.value? (allowOpaque := true)).map (·.getUsedConstants)).getD #[])
    let mut reach : NameSet := {}
    for c in used do
      let (s, memo') := (depReach env roots c).run depMemo
      depMemo := memo'
      reach := reach.append s
    for c in reach do
      if c != n then
        depPairs := depPairs.push (Json.arr #[Json.str n.toString, Json.str c.toString])

  -- 5. Anchor ownership (the drift sub-item of blueprint_deviation)
  let mut statusPairs : Array (String × Json) := #[]
  for n in anchorNames do
    statusPairs := statusPairs.push (n.toString, Json.str (declStatus env roots n))

  let mut censusPairs : Array (String × Json) := #[]
  for (n, h) in censusArr do
    censusPairs := censusPairs.push (n.toString, u64Str h)

  let out := Json.mkObj [
    ("importGraph", Json.mkObj graphPairs.toList),
    ("localModules", Json.arr localMods),
    ("census", Json.mkObj censusPairs.toList),
    ("dupMatches", Json.mkObj dupPairs.toList),
    ("deprecatedRefs", Json.arr depPairs),
    ("anchorStatus", Json.mkObj statusPairs.toList),
  ]
  IO.FS.writeFile outPath out.pretty
  IO.println s!"opal_metrics: {censusArr.size} local decls, {dupPairs.size} dup matches -> {outPath}"
  return 0
