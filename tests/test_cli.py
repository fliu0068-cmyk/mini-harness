"""CLI contract tests for run / stats / resume / resolve (docs/04 §5)."""

from __future__ import annotations

import json

from mini_harness.cli import main


def test_cli_run_mock(capsys) -> None:
    rc = main(["run", "list markdown files", "--mock"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "core_hash=" in out
    assert "full_hash=" in out
    assert "cache_hit=" in out
    assert "prefix_stable_rate=" in out
    assert "Baseline mock run completed." in out


def test_cli_stats_markdown_and_json(capsys) -> None:
    rc_md = main(["stats", "--mock-demo"])
    assert rc_md == 0
    out_md = capsys.readouterr().out
    assert "| strategy |" in out_md
    assert "prefix_stable_rate" in out_md

    rc_json = main(["stats", "--mock-demo", "--json"])
    assert rc_json == 0
    data = json.loads(capsys.readouterr().out)
    assert data["broken_pairs"] == 0
    assert data["prefix_stable_rate"] == 1.0


def test_cli_resume_and_resolve_contract_exit_codes(capsys) -> None:
    rc_resume = main(["resume", "sess_demo"])
    assert rc_resume == 2
    assert "v0.3" in capsys.readouterr().err

    rc_resolve = main(["resolve", "sess_demo", "call_1", "--as", "failed", "--note", "checked"])
    assert rc_resolve == 2
    err = capsys.readouterr().err
    assert "call_id=call_1" in err
    assert "decision=failed" in err
