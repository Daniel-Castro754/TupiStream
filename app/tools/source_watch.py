"""Resume o relatório do source_audit em markdown para o Source Watch.

Uso:
    python -m app.tools.source_watch --report reports/source-audit.json
    python -m app.tools.source_watch --report reports/source-audit.json --markdown issue.md
    python -m app.tools.source_watch --report reports/source-audit.json --failed-count
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.tools.source_audit import OK_STATUSES, SKIP_STATUSES

STATUS_LABELS = {
    "ok": "ok",
    "empty": "sem resultados",
    "timeout": "timeout",
    "error": "erro",
    "disabled": "desabilitada",
    "not_configured": "sem configuração",
    "sem_catalogo": "sem catálogo local",
    "pending": "pendente de aprovação",
}


def load_report(path: str | Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise ValueError("relatório inválido")
    return data


def merge_reports(reports: list[dict]) -> dict:
    """Junta relatórios de fontes e de addons públicos em um só."""
    results: list[dict] = []
    for report in reports:
        results.extend(row for row in report.get("results", []) if isinstance(row, dict))
    return {
        "generated_at": reports[0].get("generated_at", "") if reports else "",
        "results": results,
    }


def failed_results(report: dict) -> list[dict]:
    return [
        row
        for row in report.get("results", [])
        if row.get("status") not in OK_STATUSES + SKIP_STATUSES
    ]


def _cell(value: object) -> str:
    return " ".join(str(value or "").split()).replace("|", "\\|")[:160]


def render_markdown(report: dict) -> str:
    results = report.get("results", [])
    failed = failed_results(report)
    verdes = sum(1 for row in results if row.get("status") in OK_STATUSES)
    lines = [
        f"## Source Watch — {report.get('generated_at', 'sem data')}",
        "",
        f"{len(results)} fonte(s) auditada(s): {verdes} ok/vazia, {len(failed)} com falha.",
        "",
        "| Fonte | Status | Resultados | Tempo (ms) | Detalhe |",
        "|---|---|---:|---:|---|",
    ]
    for row in results:
        status = STATUS_LABELS.get(str(row.get("status")), str(row.get("status")))
        detail = _cell(row.get("error")) or _cell(row.get("origin"))
        lines.append(
            f"| {_cell(row.get('id'))} | {status} | {row.get('count', 0)} | "
            f"{row.get('elapsed_ms', 0)} | {detail} |"
        )
    if failed:
        lines += ["", "### Ação sugerida", ""]
        for row in failed:
            lines.append(
                f"- `{_cell(row.get('id'))}`: verificar domínio/bloqueio ou desabilitar a fonte "
                f"(`{_cell(row.get('error'))}`)"
            )
    lines += [
        "",
        "_Relatório gerado por `python -m app.tools.source_audit` no workflow Source Watch._",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Markdown do relatório do Source Watch.")
    parser.add_argument(
        "--report", action="append", required=True, help="Relatório JSON (repetível)."
    )
    parser.add_argument("--markdown", help="Grava o markdown neste arquivo.")
    parser.add_argument(
        "--summary", help="Acrescenta o markdown a este arquivo (ex.: job summary)."
    )
    parser.add_argument(
        "--failed-count", action="store_true", help="Imprime só o número de fontes com falha."
    )
    args = parser.parse_args(argv)
    report = merge_reports([load_report(path) for path in args.report])
    if args.failed_count:
        print(len(failed_results(report)))
        return 0
    markdown = render_markdown(report)
    if args.markdown:
        Path(args.markdown).parent.mkdir(parents=True, exist_ok=True)
        Path(args.markdown).write_text(markdown, encoding="utf-8")
    if args.summary:
        with Path(args.summary).open("a", encoding="utf-8") as handle:
            handle.write(markdown)
    if not args.markdown and not args.summary:
        print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
