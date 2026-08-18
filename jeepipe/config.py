"""Central configuration. Every tunable lives here."""
from __future__ import annotations

import os
from datetime import datetime
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    # --- paths -------------------------------------------------------------
    zip_path: Path = PROJECT_ROOT / "JEE.zip"
    source_root: Path = PROJECT_ROOT / "work" / "JEE"          # unzipped tree
    output_root: Path = PROJECT_ROOT / "output"                # mirrors source tree
    state_dir: Path = PROJECT_ROOT / "state"                   # checkpoint + inventory
    assets_dir: Path = PROJECT_ROOT / "work" / "assets"        # cropped PNGs (support only)
    log_dir: Path = PROJECT_ROOT / "logs"

    # --- rendering / images ------------------------------------------------
    crop_dpi: int = 200            # render dpi for region crops embedded in Excel
    ocr_dpi: int = 300             # render dpi for OCR (higher = better OCR)
    crop_pad_pt: float = 2.0       # padding around a cropped region, PDF points
    max_img_width_px: int = 430    # cap for embedded figure width    # cap for embedded image width
    max_img_height_px: int = 430   # cap for embedded image height
    min_meaningful_img_px: int = 18  # smaller crops are treated as noise
    max_row_height_pt: float = 620.0

    # --- text handling -----------------------------------------------------
    garble_ratio_threshold: float = 0.02   # fraction of undecodable glyphs that flags a field
    min_question_chars: int = 8
    line_merge_tol_pt: float = 2.5

    # --- excel layout ------------------------------------------------------
    col_widths: dict = field(default_factory=lambda: {
        "question_id": 11, "year": 7, "exam": 15, "subject": 12, "topic": 26,
        "question": 62, "option_a": 30, "option_b": 30, "option_c": 30,
        "option_d": 30, "answer": 12, "explanation": 62,
    })
    header_fill: str = "FF1F3864"
    freeze_panes: str = "F2"

    # --- ocr ---------------------------------------------------------------
    ocr_enabled: bool = True
    tesseract_cmd: str = os.environ.get("TESSERACT_CMD", "tesseract")
    tesseract_lang: str = "eng"
    tesseract_psm: int = 6
    ocr_min_conf: float = 60.0     # mean word confidence below this -> flag

    # --- scope -------------------------------------------------------------
    include_barch_bplan: bool = False   # B.Arch / B.Plan drawing+aptitude papers
    skip_existing: bool = True         # checkpoint resume
    run_id: str = ""

    def begin_fresh_run(self) -> Path:
        """Create an isolated output root for one complete batch invocation."""
        self.run_id = datetime.now().strftime("run_%Y%m%d_%H%M%S_%f")
        self.output_root = PROJECT_ROOT / "output" / self.run_id
        self.skip_existing = False
        self.ensure_dirs()
        return self.output_root

    # --- topic classification ---------------------------------------------
    topic_min_score: float = 2.0
    topic_min_margin: float = 1.0

    def ensure_dirs(self) -> None:
        for p in (self.source_root, self.output_root, self.state_dir,
                  self.assets_dir, self.log_dir):
            p.mkdir(parents=True, exist_ok=True)


CONFIG = Config()

SCHEMA_COLUMNS = [
    "question_id", "year", "exam", "subject", "topic", "question",
    "option_a", "option_b", "option_c", "option_d", "answer", "explanation",
]

IMAGE_COLUMNS = ["question", "option_a", "option_b", "option_c", "option_d", "explanation"]
