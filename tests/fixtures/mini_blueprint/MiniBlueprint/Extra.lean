import MiniBlueprint.Basic

/-- Wrapper structure with a parameter (the anchor theorem statement references it, exercising the inductive closure). -/
structure Wrapped (α : Type u) where
  val : α

/-- Anchor theorem referencing the structure. -/
theorem wrapped_eq (a : Nat) : (Wrapped.mk (myAdd a 0)).val = a := by
  show myAdd a 0 = a
  unfold myAdd; omega
