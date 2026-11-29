"""Pipeline stages, in order. Each is a function that takes the RunContext, logs its decisions,
and raises StageFailed with an actionable message when it can't handle the repo."""
from . import alerts, compile, dashboard, instrument, intake, manifest, runbooks, slos, validate

STAGES = [
    ("intake", "Intake", intake.run),
    ("manifest", "Manifest", manifest.run),
    ("instrument", "Instrument", instrument.run),
    ("slos", "SLOs", slos.run),
    ("alerts", "Alerts", alerts.run),
    ("dashboard", "Dashboard", dashboard.run),
    ("runbooks", "Runbooks", runbooks.run),
    ("compile", "Compile for backend", compile.run),
    ("validate", "Validate", validate.run),
]
