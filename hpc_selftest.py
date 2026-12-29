"""Arithmetic regression self-test for the HPC Level Survey plugin.

The cases encode the rules the levelling reduction must satisfy: ordinary
intermediate sights reduce without complaint, a change point booked as IS+BS
moves the plane of collimation without warning, a station that only holds a
backsight is never reduced, and a foresight that closes no setup is reported.

Run it from the plugin menu inside QGIS, or hand the reduction in directly
with ``run_self_test(compute_levels)`` for a run outside QGIS.
"""

import collections

EPSILON = 1e-9
START_RL = 100.0
TOLERANCE = 0.002

Check = collections.namedtuple("Check", "label probe")
Case = collections.namedtuple("Case", "name rows bm_rl tol checks")
Executed = collections.namedtuple("Executed", "case diagnostics error")
Record = collections.namedtuple("Record", "case label ok detail")


def row(station="", chainage="", bs="", sight="", fs="", feature="", x="", y="", remarks=""):
    """Build one field-book row in the raw text shape the reduction reads."""
    return {
        "station": str(station), "chainage": str(chainage), "bs": str(bs),
        "is": str(sight), "fs": str(fs), "feature": str(feature),
        "x": str(x), "y": str(y), "remarks": str(remarks),
    }


def dig(source, path):
    """Resolve a ``points[1].rl`` style path against nested dicts and lists."""
    current = source
    for part in path.replace("]", "").replace("[", ".").split("."):
        if not part:
            continue
        current = current[int(part)] if isinstance(current, list) else current[part]
    return current


def value(path, want, eps=None):
    """Check the diagnostics value at ``path`` against ``want``."""
    def probe(diagnostics):
        got = dig(diagnostics, path)
        if eps is not None:
            ok = isinstance(got, (int, float)) and abs(got - want) <= eps
        else:
            ok = got == want
        return ok, f"got {got!r}, want {want!r}"
    return Check(f"{path} {'~=' if eps is not None else '=='} {want!r}", probe)


def is_none(path):
    """Check the diagnostics value at ``path`` is None."""
    def probe(diagnostics):
        got = dig(diagnostics, path)
        return got is None, f"got {got!r}"
    return Check(f"{path} is None", probe)


def not_none(path):
    """Check a value was produced at ``path``."""
    def probe(diagnostics):
        got = dig(diagnostics, path)
        return got is not None, f"got {got!r}"
    return Check(f"{path} is not None", probe)


def size(path, count):
    """Check the list at ``path`` holds exactly ``count`` entries."""
    def probe(diagnostics):
        got = len(dig(diagnostics, path) or [])
        return got == count, f"{path} holds {got} entries"
    return Check(f"{path} holds {count} entries", probe)


def at_least(path, count):
    """Check the list at ``path`` holds at least ``count`` entries."""
    def probe(diagnostics):
        got = len(dig(diagnostics, path) or [])
        return got >= count, f"{path} holds {got} entries"
    return Check(f"{path} holds at least {count} entries", probe)


def agree(left, right):
    """Check two diagnostic values agree within the epsilon."""
    def probe(diagnostics):
        a, b = dig(diagnostics, left), dig(diagnostics, right)
        ok = isinstance(a, (int, float)) and isinstance(b, (int, float)) and abs(a - b) <= EPSILON
        return ok, f"{left} {a!r}, {right} {b!r}"
    return Check(f"{left} == {right}", probe)


def mentions(path, text):
    """Check some entry of the list at ``path`` mentions ``text``."""
    def probe(diagnostics):
        entries = dig(diagnostics, path) or []
        joined = " ".join(str(entry) for entry in entries)
        return text in joined, f"{path} holds {entries!r}"
    return Check(f"{path} mentions {text!r}", probe)


def no_entry(path, key, want):
    """Check no dict in the list at ``path`` has ``key`` set to ``want``."""
    def probe(diagnostics):
        entries = dig(diagnostics, path) or []
        hits = [entry for entry in entries if entry.get(key) == want]
        return not hits, f"{len(hits)} matching entries in {path}"
    return Check(f"no {path} entry has {key} == {want!r}", probe)


class Discovery:
    """Finds the regression cases: a field book paired with the checks it asserts."""

    def cases(self):
        """Return every case the reduction must satisfy."""
        return [
            self._ordinary_sights(),
            self._change_point_booked_as_is(),
            self._setup_only_station(),
            self._foresight_closing_no_setup(),
        ]

    def _ordinary_sights(self):
        """One backsight, one intermediate sight, one closing foresight."""
        rows = [row(station="TBM1", bs=1.0), row(station="A", sight=0.5), row(station="B", fs=0.4)]
        checks = [
            size("warnings", 0),
            not_none("points[1].rl"),
            agree("diff_rl", "diff_sight"),
            value("sum_bs", 1.0, eps=EPSILON),
            value("sum_fs", 0.4, eps=EPSILON),
        ]
        return Case("ordinary sights", rows, START_RL, TOLERANCE, checks)

    def _change_point_booked_as_is(self):
        """A change point booked as IS+BS raises no warning and moves the collimation."""
        rows = [row(station="TBM1", bs=1.0), row(station="CP1", sight=0.5, bs=0.8), row(station="B", fs=0.3)]
        checks = [
            value("points[1].rl", 100.5, eps=EPSILON),
            value("points[1].hpc", 101.3, eps=EPSILON),
            value("points[2].rl", 101.0, eps=EPSILON),
            value("sum_bs", 1.8, eps=EPSILON),
            value("sum_fs", 0.8, eps=EPSILON),
            agree("diff_rl", "diff_sight"),
            size("warnings", 0),
            value("n_setups", 2),
        ]
        return Case("change point booked as IS+BS", rows, START_RL, TOLERANCE, checks)

    def _setup_only_station(self):
        """A station that only sets up is never reduced and is reported."""
        rows = [row(station="TBM1", bs=1.0), row(station="LONE", bs=0.7), row(station="B", fs=0.4)]
        checks = [
            is_none("points[1].rl"),
            is_none("points[1].hpc"),
            no_entry("reduced", "row", 1),
            value("sum_bs", 1.0, eps=EPSILON),
            at_least("warnings", 1),
            mentions("warnings", "LONE"),
        ]
        return Case("setup-only station", rows, START_RL, TOLERANCE, checks)

    def _foresight_closing_no_setup(self):
        """A foresight that closes no setup is reported once, and the identity holds."""
        rows = [row(station="TBM1", bs=1.0), row(station="B", fs=0.4), row(station="C", fs=0.2)]
        checks = [
            size("warnings", 1),
            agree("diff_rl", "diff_sight"),
        ]
        return Case("foresight closing no setup", rows, START_RL, TOLERANCE, checks)


class Executor:
    """Runs discovered cases against the reduction under test."""

    def run(self, reduce_levels, case):
        """Execute one case, capturing the diagnostics or the raised error."""
        try:
            diagnostics = reduce_levels(case.rows, case.bm_rl, case.tol)
        except Exception as exc:
            return Executed(case, None, exc)
        return Executed(case, diagnostics, None)


class Verification:
    """Turns executed cases into pass/fail records."""

    def judge(self, executed):
        """Evaluate every check of one executed case."""
        if executed.error is not None:
            detail = f"{type(executed.error).__name__}: {executed.error}"
            return [Record(executed.case.name, "reduction runs", False, detail)]
        return [self._record(executed.case.name, check, executed.diagnostics)
                for check in executed.case.checks]

    def _record(self, name, check, diagnostics):
        """Evaluate one check, treating an error inside the check as a failure."""
        try:
            ok, detail = check.probe(diagnostics)
        except Exception as exc:
            return Record(name, check.label, False, f"check error {type(exc).__name__}: {exc}")
        return Record(name, check.label, bool(ok), detail)

    def summary(self, records):
        """Return (passed, total) over all records."""
        return sum(1 for record in records if record.ok), len(records)


def run_self_test(reduce_levels=None):
    """Run every case; returns (records, (passed, total)).

    Hand in a reduction to test it directly, or leave it out to use the
    plugin's own ``compute_levels``.
    """
    if reduce_levels is None:
        reduce_levels = _import_reduction()
    records = []
    for case in Discovery().cases():
        records.extend(Verification().judge(Executor().run(reduce_levels, case)))
    return records, Verification().summary(records)


def summary_line(records):
    """One-line verdict for the report header."""
    passed, total = Verification().summary(records)
    if passed == total:
        return f"All {total} arithmetic checks passed."
    return f"{total - passed} of {total} arithmetic checks FAILED."


def format_report(records):
    """Render every record, with the detail of each failure."""
    lines = []
    for record in records:
        lines.append(f"{'PASS' if record.ok else 'FAIL'}  {record.case} :: {record.label}")
        if not record.ok:
            lines.append(f"      {record.detail}")
    return "\n".join(lines)


def _import_reduction():
    """Import ``compute_levels`` from the dialog module.

    Resolves two ways: as part of the ``hpc_level_survey`` package (how QGIS
    loads it) and as a plain module with the plugin folder on ``sys.path``.
    When neither works, raises ``ImportError`` explaining the third option --
    calling ``run_self_test(reduce_levels=...)`` with the reduction passed in.
    """
    errors = []
    try:
        from .hpc_survey_dialog import compute_levels
        return compute_levels
    except (ImportError, ValueError) as err:
        errors.append("package import: %s" % err)
    try:
        from hpc_survey_dialog import compute_levels
        return compute_levels
    except (ImportError, ValueError) as err:
        errors.append("plain import: %s" % err)
    raise ImportError(
        "hpc_selftest could not reach compute_levels in hpc_survey_dialog.py. "
        "Load this file as part of the hpc_level_survey package (as QGIS does), "
        "or put the plugin folder on sys.path in a QGIS Python environment. "
        "Alternatively call run_self_test(reduce_levels=...) and pass the "
        "reduction function in directly. Last errors: %s" % "; ".join(errors)
    )
