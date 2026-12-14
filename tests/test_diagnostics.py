from usd_optimize_app.diagnostics import parse_stage_metrics, parse_stage_stats


def test_parse_stage_stats_reads_worker_table() -> None:
    output = """
| Prim Type  Count  Inactive  Invisible |
| Sphere     1      0         0         |
| Xform      1      1         0         |
| Total      2      1         0         |
"""

    stats = parse_stage_stats(output)

    assert [(stat.prim_type, stat.count, stat.inactive, stat.invisible) for stat in stats] == [
        ("Sphere", "1", "0", "0"),
        ("Xform", "1", "1", "0"),
        ("Total", "2", "1", "0"),
    ]


def test_parse_stage_stats_retains_annotated_counts_and_metrics() -> None:
    output = """
| Faces: 1,236 |
| Vertices: 1,286 |
| Renderable Geometries: 1 |
| Material    1 (1 unique)              0         --        |
| Mesh        1 (4 disjoint, 1 unique)  0         0         |
"""

    stats = parse_stage_stats(output)
    metrics = parse_stage_metrics(output)

    assert [(stat.prim_type, stat.count) for stat in stats] == [
        ("Material", "1 (1 unique)"),
        ("Mesh", "1 (4 disjoint, 1 unique)"),
    ]
    assert metrics.faces == 1236
    assert metrics.vertices == 1286
    assert metrics.renderable_geometries == 1


def test_structured_metrics_precede_console_text_and_keep_banner_fields():
    from pathlib import Path

    from usd_optimize_app.diagnostics import stage_diagnostics
    from usd_optimize_app.models import OptimizeResult

    result = OptimizeResult(
        Path("x.usda"),
        Path("y.usda"),
        "diagnostics",
        True,
        0,
        ["printStats"],
        worker_output="| Faces: 1,234 |\n| Vertices: 77 |\n| Total  98  0  0 |",
        operation_results=[
            {
                "operation": "printStats",
                "output": {
                    "analysis": {
                        "types": {
                            "Mesh": {"count": 2, "extra": "2 unique", "inactive": 0, "invisible": 1}
                        },
                        "prims": 2,
                        "vertices": 0,
                        "invisible": 1,
                        "inactive": 0,
                    }
                },
            }
        ],
    )
    rows, metrics = stage_diagnostics(result)
    assert rows[0].count == "2 (2 unique)"
    assert rows[-1].numeric_count == 2
    assert metrics.vertices == 0 and metrics.faces == 1234
    result.operation_results[0]["output"] = {"analysis": {"types": {"Mesh": None}, "prims": 2}}
    rows, metrics = stage_diagnostics(result)
    assert rows[-1].numeric_count == 98
    assert metrics.vertices == 77
