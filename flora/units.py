"""Physical quantities. Each unit maps to (dimension, factor, offset) into a canonical unit."""
from __future__ import annotations
from dataclasses import dataclass

# canonical: mL, mL/min, sccm, °C, bar, min, mm, W, mol/L, g, mmol
UNITS = {
    "L": ("volume", 1000.0, 0), "mL": ("volume", 1.0, 0), "ml": ("volume", 1.0, 0),
    "uL": ("volume", 1e-3, 0), "µL": ("volume", 1e-3, 0), "μL": ("volume", 1e-3, 0),
    "L/min": ("flow", 1000.0, 0), "mL/min": ("flow", 1.0, 0), "ml/min": ("flow", 1.0, 0),
    "uL/min": ("flow", 1e-3, 0), "µL/min": ("flow", 1e-3, 0), "μL/min": ("flow", 1e-3, 0),
    "mL/h": ("flow", 1 / 60, 0), "L/h": ("flow", 1000 / 60, 0),
    "sccm": ("gasflow", 1.0, 0), "slpm": ("gasflow", 1000.0, 0),
    "°C": ("temperature", 1.0, 0), "℃": ("temperature", 1.0, 0), "C": ("temperature", 1.0, 0),
    "K": ("temperature", 1.0, -273.15),
    "bar": ("pressure", 1.0, 0), "psi": ("pressure", 0.0689476, 0), "MPa": ("pressure", 10.0, 0),
    "kPa": ("pressure", 0.01, 0), "atm": ("pressure", 1.01325, 0),
    "s": ("time", 1 / 60, 0), "min": ("time", 1.0, 0), "h": ("time", 60.0, 0),
    "um": ("length", 1e-3, 0), "µm": ("length", 1e-3, 0), "μm": ("length", 1e-3, 0),
    "nm": ("length", 1e-6, 0), "mm": ("length", 1.0, 0), "cm": ("length", 10.0, 0), "m": ("length", 1000.0, 0),
    "W": ("power", 1.0, 0),
    "M": ("concentration", 1.0, 0), "mM": ("concentration", 1e-3, 0), "mol/L": ("concentration", 1.0, 0),
    "mg": ("mass", 1e-3, 0), "g": ("mass", 1.0, 0),
    "mmol": ("amount", 1.0, 0), "mol": ("amount", 1000.0, 0),
}

_DISPLAY = {"ml": "mL", "ml/min": "mL/min", "uL": "µL", "μL": "µL", "uL/min": "µL/min",
            "μL/min": "µL/min", "um": "µm", "μm": "µm", "℃": "°C", "C": "°C"}


def fmt(x: float) -> str:
    return f"{x:.4g}" if abs(x) < 10000 else f"{x:.0f}"


@dataclass(frozen=True)
class Quantity:
    value: float
    unit: str

    @property
    def dimension(self) -> str:
        return UNITS[self.unit][0]

    @property
    def canonical(self) -> float:
        _, factor, offset = UNITS[self.unit]
        return self.value * factor + offset

    def __str__(self):
        number = str(int(self.value)) if self.value == int(self.value) else repr(self.value)
        return f"{number} {_DISPLAY.get(self.unit, self.unit)}"
