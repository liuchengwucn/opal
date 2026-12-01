/-- Custom addition (anchor def, appears in the definition closure of the anchor theorem statement). -/
def myAdd (a b : Nat) : Nat := a + b

/-- Commutativity of addition (anchor theorem). -/
theorem myAdd_comm (a b : Nat) : myAdd a b = myAdd b a := by
  unfold myAdd; omega

/-- Helper lemma, not an anchor; the contract allows it to change freely. -/
theorem helper_assoc (a b c : Nat) : myAdd (myAdd a b) c = myAdd a (myAdd b c) := by
  unfold myAdd; omega
