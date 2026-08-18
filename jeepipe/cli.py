"""Command line interface.

    python -m jeepipe unzip                 # expand JEE.zip into work/JEE (folders kept)
    python -m jeepipe inventory             # build state/inventory.csv
    python -m jeepipe run                   # process everything (resumable)
    python -m jeepipe run --only "JEE_2024/*feb 1 Shift 1*"
    python -m jeepipe one "<path to pdf>"   # process a single PDF
    python -m jeepipe report                # rebuild the report from the checkpoint
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import logging
import sys
import zipfile
from pathlib import Path

from .checkpoint import Checkpoint
from .config import CONFIG
from .inventory import inspect_pdf
from .pipeline import in_scope, load_or_build_inventory, process_paper, review_rows, safe_output_path
from .report import write_csv, write_review, write_xlsx


def setup_logging(verbose: bool = False) -> None:
    CONFIG.ensure_dirs()
    fmt = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
    handlers = [logging.StreamHandler(sys.stdout),
                logging.FileHandler(CONFIG.log_dir / "pipeline.log", encoding="utf-8")]
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format=fmt, handlers=handlers, force=True)
    logging.getLogger("PIL").setLevel(logging.WARNING)


def cmd_unzip(args: argparse.Namespace) -> int:
    src = Path(args.zip or CONFIG.zip_path)
    dest = Path(args.dest or CONFIG.source_root).parent
    dest.mkdir(parents=True, exist_ok=True)
    if not src.exists():
        print(f"zip not found: {src}")
        return 2
    with zipfile.ZipFile(src) as z:
        z.extractall(dest)
    print(f"extracted {src} -> {dest} (original archive untouched)")
    return 0


def cmd_inventory(args: argparse.Namespace) -> int:
    metas = load_or_build_inventory(rebuild=getattr(args, "rebuild_inventory", False))
    print(f"{len(metas)} PDFs inventoried -> {CONFIG.state_dir / 'inventory.csv'}")
    fam: dict[str, int] = {}
    for m in metas:
        fam[m.family] = fam.get(m.family, 0) + 1
    for k, v in sorted(fam.items(), key=lambda kv: -kv[1]):
        print(f"  {k:14s} {v}")
    return 0


def _finish(rows: list[dict], review: list[dict]) -> None:
    rep_dir = CONFIG.output_root / "_report"
    write_csv(rows, rep_dir / "processing_report.csv")
    write_xlsx(rows, rep_dir / "processing_report.xlsx")
    write_review(review, rep_dir / "manual_review.csv")
    print(f"\nreport  -> {rep_dir / 'processing_report.xlsx'}")
    print(f"review  -> {rep_dir / 'manual_review.csv'} ({len(review)} entries)")


def cmd_run(args: argparse.Namespace) -> int:
    run_root = CONFIG.begin_fresh_run()
    print(f"fresh run output -> {run_root}")
    if args.include_barch:
        CONFIG.include_barch_bplan = True
    if args.no_ocr:
        CONFIG.ocr_enabled = False
    metas = load_or_build_inventory(rebuild=args.rebuild_inventory)
    if args.only:
        metas = [m for m in metas if fnmatch.fnmatch(m.rel_path, args.only)]
    ck = Checkpoint(CONFIG.state_dir / f"checkpoint_{CONFIG.run_id}.jsonl")
    rows: list[dict] = []
    review: list[dict] = []
    total = len(metas)
    for i, meta in enumerate(metas, 1):
        ok, why = in_scope(meta)
        if not ok:
            print(f"[{i}/{total}] SKIP {meta.rel_path}: {why}")
            rows.append({"source_pdf": meta.rel_path, "exam": meta.exam,
                         "year": meta.year, "layout_family": meta.family,
                         "pdf_pages": meta.pages, "validation_status": "SKIPPED",
                         "failure_reason": why})
            continue
        out = safe_output_path(meta)
        print(f"[{i}/{total}] {meta.rel_path} ({meta.family}, {meta.pages}p)")
        row = process_paper(meta, crop_policy=args.crop_policy, out_path=out)
        review.extend(review_rows(row))
        public = {k: v for k, v in row.items() if not k.startswith("_")}
        rows.append(public)
        ck.record(rel_path=meta.rel_path, sha1=meta.sha1, output=row.get("output_workbook") and str(out),
                  status="ok" if row["validation_status"].startswith("PASS") else "error",
                  validation=row["validation_status"], row=public)
        print(f"      -> {row['validation_status']} | {row['questions_extracted']} q, "
              f"{row['answers_extracted']} ans, imgs q={row.get('images_embedded_question', 0)} "
              f"| {row['_seconds']}s")
        if row.get("_traceback") and args.verbose:
            print(row["_traceback"])
    _finish(rows, review)
    return 0


def cmd_one(args: argparse.Namespace) -> int:
    CONFIG.ensure_dirs()
    if args.no_ocr:
        CONFIG.ocr_enabled = False
    path = Path(args.pdf).resolve()
    if not path.exists():
        print(f"not found: {path}")
        return 2
    root = CONFIG.source_root if str(path).startswith(str(CONFIG.source_root)) else path.parent
    meta = inspect_pdf(path, root)
    print(json.dumps({"family": meta.family, "exam": meta.exam, "year": meta.year,
                      "paper": meta.paper, "shift": meta.shift, "date": meta.date,
                      "pages": meta.pages, "needs_ocr": meta.needs_ocr,
                      "repaired": meta.repaired, "notes": meta.notes}, indent=2))
    out = Path(args.out) if args.out else safe_output_path(meta)
    row = process_paper(meta, crop_policy=args.crop_policy, out_path=out)
    if row.get("_traceback"):
        print(row["_traceback"])
    public = {k: v for k, v in row.items() if not k.startswith("_")}
    print(json.dumps(public, indent=2, default=str))
    review = review_rows(row)
    if args.report:
        _finish([public], review)
    print(f"\nworkbook -> {out}")
    print(f"questions needing review: {len(review)}")
    return 0 if row["validation_status"].startswith("PASS") else 1


def cmd_verify(args: argparse.Namespace) -> int:
    """Independently re-validate every workbook already in output/."""
    from .validate import verify_existing
    root = Path(args.dir or CONFIG.output_root)
    books = sorted(p for p in root.rglob("*.xlsx") if "_report" not in p.parts)
    bad = 0
    total_images = 0
    for wb_path in books:
        vr = verify_existing(wb_path)
        total_images += sum(vr.images_embedded.values())
        status = "OK  " if vr.ok and not vr.warnings else ("WARN" if vr.ok else "FAIL")
        if not vr.ok:
            bad += 1
        line = f"[{status}] {wb_path.relative_to(root)}  rows={vr.rows} imgs={sum(vr.images_embedded.values())}"
        if vr.errors:
            line += "  :: " + "; ".join(vr.errors[:3])
        print(line)
    print(f"\n{len(books)} workbooks, {total_images} embedded images, {bad} failing")
    return 1 if bad else 0


def cmd_report(args: argparse.Namespace) -> int:
    ck = Checkpoint()
    rows = [rec["row"] for rec in ck.records.values() if rec.get("row")]
    _finish(rows, [])
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="jeepipe", description="JEE paper -> Excel pipeline")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    u = sub.add_parser("unzip", help="expand the archive, keeping folder structure")
    u.add_argument("--zip", default=None)
    u.add_argument("--dest", default=None)
    u.set_defaults(func=cmd_unzip)

    i = sub.add_parser("inventory", help="inspect every PDF and write inventory.csv")
    i.add_argument("--rebuild-inventory", action="store_true")
    i.set_defaults(func=cmd_inventory)

    r = sub.add_parser("run", help="process every question paper (resumable)")
    r.add_argument("--only", default=None, help="glob on the relative path")
    r.add_argument("--force", action="store_true", help="ignore the checkpoint")
    r.add_argument("--crop-policy", choices=["figures"], default="figures",
                   help="figures: embed detected artwork only (text stays text)")
    r.add_argument("--include-barch", action="store_true")
    r.add_argument("--no-ocr", action="store_true")
    r.add_argument("--rebuild-inventory", action="store_true",
                   help="ignore cached metadata and inspect every PDF again")
    r.set_defaults(func=cmd_run)

    o = sub.add_parser("one", help="process a single PDF")
    o.add_argument("pdf")
    o.add_argument("--out", default=None)
    o.add_argument("--crop-policy", choices=["figures"], default="figures")
    o.add_argument("--no-ocr", action="store_true")
    o.add_argument("--report", action="store_true")
    o.set_defaults(func=cmd_one)

    v = sub.add_parser("verify", help="re-validate the workbooks already produced")
    v.add_argument("--dir", default=None)
    v.set_defaults(func=cmd_verify)

    rep = sub.add_parser("report", help="rebuild reports from the checkpoint")
    rep.set_defaults(func=cmd_report)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(args.verbose)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
