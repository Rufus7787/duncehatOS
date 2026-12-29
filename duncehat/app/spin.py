"""
spin.py - number boxes that don't eat digits.

Qt's own spin box refuses a digit that would make the number too big: type 60 in a box that goes up to 30 and only
the 6 stays, and 6 is what went to the MPC (HW 2026-12-28, Reverb HF damp). These boxes let you type it and turn it
into the nearest value that is allowed when you press Enter: 60 -> 30.

How: Qt asks validate() after every key. "Invalid" = the key is refused; "Intermediate" = fine so far, not a final
value. So a number outside the range becomes Intermediate, and on Enter Qt calls fixup() to repair it.
"""
from PySide6.QtGui import QValidator
from PySide6.QtWidgets import QDoubleSpinBox, QSpinBox


class _Clamp:
    """Mixed into both boxes below (they only differ in how a number is read from the text)."""

    def _typed(self, text):
        """The number in the text, without prefix / suffix, or None."""
        t = text.strip()
        for part, cut in ((self.prefix().strip(), str.removeprefix), (self.suffix().strip(), str.removesuffix)):
            if part:
                t = cut(t, part).strip()
        t = t.replace("\u2212", "-")
        try:
            return int(t) if isinstance(self, QSpinBox) else float(t.replace(",", "."))
        except ValueError:
            return None

    def validate(self, text, pos):
        got = super().validate(text, pos)
        state = got[0] if isinstance(got, tuple) else got
        v = self._typed(text)
        if state == QValidator.State.Invalid and v is not None and not self.minimum() <= v <= self.maximum():
            return QValidator.State.Intermediate, text, pos
        return got

    def fixup(self, text):
        v = self._typed(text)
        if v is None:
            return super().fixup(text)
        return self.prefix() + self.textFromValue(max(self.minimum(), min(self.maximum(), v))) + self.suffix()


class SpinBox(_Clamp, QSpinBox):
    pass


class DoubleSpinBox(_Clamp, QDoubleSpinBox):
    pass
