#!/usr/bin/env python3
"""
qmk-layout-fmt — Formatter for QMK keymap.c LAYOUT() blocks.

Formats LAYOUT() layer blocks in QMK keymap files. Auto-detects layout shape
from standard QMK LAYOUT macro names (split_RxC_T, ortho_RxC, etc.). Custom
macros can be configured via .qmk-layout-fmt.toml.

Usage:
    qmk-layout-fmt <file>                     Format in place (default)
    qmk-layout-fmt <file> --check             Check only (exit 1 if unformatted)
    qmk-layout-fmt <file> --uniform           Align all layers to same widths

Layout shape override:
    --main-rows N       Number of main key rows
    --cols-per-side N   Keys per side per row
    --thumb-per-side N  Thumb keys per side (default: 0)
"""

import argparse
import re
import sys
import tomllib
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path


# ─────────────────────────────────────────────────────────────
# Constants (formatting style)
# ─────────────────────────────────────────────────────────────

PAD_GAP = 8
MIN_COL_SPACING = 2
THUMB_SPACING = 2
ROW_INDENT = "        "  # 8 spaces

# Colors
RED = "\033[31m"
GREEN = "\033[32m"
DIM = "\033[2m"
BOLD = "\033[1m"
RESET = "\033[0m"

CONFIG_FILENAME = ".qmk-layout-fmt.toml"

# Matches any [layer] = LAYOUT...( pattern
LAYER_RE = re.compile(r'\[(\w+)\]\s*=\s*(\w*LAYOUT\w*)\s*\(')


# ─────────────────────────────────────────────────────────────
# Layout shape
# ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class LayoutShape:
    """Describes the physical shape of a keyboard layout (split rendering)."""
    main_rows: int
    cols_per_side: int
    thumb_per_side: int = 0

    @property
    def cols_total(self) -> int:
        return self.cols_per_side * 2

    @property
    def thumb_total(self) -> int:
        return self.thumb_per_side * 2

    @property
    def total_keys(self) -> int:
        return self.main_rows * self.cols_total + self.thumb_total


def detect_shape(layout_name: str) -> LayoutShape | None:
    """Auto-detect layout shape from a standard QMK LAYOUT macro name."""

    # split_{R}x{C}_{T} — e.g. LAYOUT_split_3x6_3
    m = re.match(r'LAYOUT_split_(\d+)x(\d+)_(\d+)$', layout_name)
    if m:
        return LayoutShape(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    # ortho_{R}x{C} — e.g. LAYOUT_ortho_4x12
    m = re.match(r'LAYOUT_ortho_(\d+)x(\d+)$', layout_name)
    if m:
        rows, cols = int(m.group(1)), int(m.group(2))
        if cols % 2 == 0:
            return LayoutShape(rows, cols // 2)
        return None

    # planck_grid — 4 rows of 12
    if layout_name == "LAYOUT_planck_grid":
        return LayoutShape(4, 6)

    return None


def load_config(filepath: Path) -> dict[str, LayoutShape]:
    """Load layout shapes from .qmk-layout-fmt.toml, searching upward."""
    search_dir = filepath.parent.resolve()

    while True:
        config_path = search_dir / CONFIG_FILENAME
        if config_path.is_file():
            with open(config_path, "rb") as f:
                config = tomllib.load(f)
            shapes = {}
            for name, spec in config.get("layouts", {}).items():
                shapes[name] = LayoutShape(
                    main_rows=spec["main_rows"],
                    cols_per_side=spec["cols_per_side"],
                    thumb_per_side=spec.get("thumb_per_side", 0),
                )
            return shapes
        parent = search_dir.parent
        if parent == search_dir:
            break
        search_dir = parent

    return {}


def resolve_shape(
    layout_name: str,
    cli_shape: LayoutShape | None,
    config_shapes: dict[str, LayoutShape],
) -> LayoutShape | None:
    """Resolve shape: CLI override > config file > auto-detection."""
    if cli_shape:
        return cli_shape
    if layout_name in config_shapes:
        return config_shapes[layout_name]
    return detect_shape(layout_name)


# ─────────────────────────────────────────────────────────────
# Token parsing
# ─────────────────────────────────────────────────────────────

def strip_comments(text: str) -> str:
    """Remove C-style single-line comments."""
    return re.sub(r'//[^\n]*', '', text)


def parse_tokens(text: str) -> list[str]:
    """Parse comma-separated key tokens, respecting parentheses depth."""
    text = strip_comments(text)
    tokens = []
    depth = 0
    current = ""
    for ch in text:
        if ch == '(':
            depth += 1
            current += ch
        elif ch == ')':
            depth -= 1
            current += ch
        elif ch == ',' and depth == 0:
            token = current.strip()
            if token:
                tokens.append(token)
            current = ""
        else:
            current += ch
    token = current.strip()
    if token:
        tokens.append(token)
    return tokens


# ─────────────────────────────────────────────────────────────
# Layer block parsing
# ─────────────────────────────────────────────────────────────

@dataclass
class LayerBlock:
    """A raw layer definition extracted from the file."""
    name: str
    layout_name: str
    header: str
    all_tokens: list[str]
    start_line: int
    end_line: int


@dataclass
class ParsedLayer:
    """A layer's tokens split into pads, ready for formatting."""
    block: LayerBlock
    shape: LayoutShape
    left_pads: list[list[str]]
    right_pads: list[list[str]]
    thumb_tokens: list[str]


def find_layer_blocks(lines: list[str]) -> list[LayerBlock]:
    """Find all LAYOUT blocks in the file."""
    blocks = []
    i = 0
    while i < len(lines):
        line = lines[i]
        match = LAYER_RE.search(line)
        if match:
            layer_name = match.group(1)
            layout_name = match.group(2)
            header = line
            start_line = i

            depth = 1
            content = ""
            i += 1
            while i < len(lines) and depth > 0:
                line_text = lines[i]
                for ch_idx, ch in enumerate(line_text):
                    if ch == '(':
                        depth += 1
                    elif ch == ')':
                        depth -= 1
                        if depth == 0:
                            content += line_text[:ch_idx]
                            end_line = i
                            break
                else:
                    content += line_text + "\n"
                    i += 1
                    continue
                break
            else:
                i += 1
                continue

            all_tokens = parse_tokens(content)

            blocks.append(LayerBlock(
                name=layer_name, layout_name=layout_name,
                header=header, all_tokens=all_tokens,
                start_line=start_line, end_line=end_line,
            ))
        i += 1
    return blocks


def parse_layer_tokens(block: LayerBlock, shape: LayoutShape) -> ParsedLayer | None:
    """Split a layer block's tokens into pads. Returns None on error."""
    if len(block.all_tokens) != shape.total_keys:
        return None

    main_tokens = block.all_tokens[:shape.main_rows * shape.cols_total]
    thumb_tokens = (
        block.all_tokens[shape.main_rows * shape.cols_total:]
        if shape.thumb_per_side > 0 else []
    )

    main_rows = [
        main_tokens[r * shape.cols_total:(r + 1) * shape.cols_total]
        for r in range(shape.main_rows)
    ]

    return ParsedLayer(
        block=block,
        shape=shape,
        left_pads=[row[:shape.cols_per_side] for row in main_rows],
        right_pads=[row[shape.cols_per_side:] for row in main_rows],
        thumb_tokens=thumb_tokens,
    )


# ─────────────────────────────────────────────────────────────
# Formatting
# ─────────────────────────────────────────────────────────────

@dataclass
class ColumnWidths:
    """Pre-computed column widths for formatting."""
    left: list[int]
    right: list[int]
    max_left_str_width: int


def compute_column_widths(rows: list[list[str]]) -> list[int]:
    """Compute max token width for each column across rows."""
    if not rows:
        return []
    num_cols = max(len(row) for row in rows)
    widths = [0] * num_cols
    for row in rows:
        for col_idx, token in enumerate(row):
            widths[col_idx] = max(widths[col_idx], len(token))
    return widths


def compute_widths(layers: list[ParsedLayer]) -> ColumnWidths:
    """Compute column widths from a list of layers.
    Works for both compact (1 layer) and wide (all layers) modes."""
    all_left = [pad for layer in layers for pad in layer.left_pads]
    all_right = [pad for layer in layers for pad in layer.right_pads]

    left = compute_column_widths(all_left)
    right = compute_column_widths(all_right)

    max_left_str_width = max(
        len(format_pad(pad, left, MIN_COL_SPACING))
        for pad in all_left
    )

    return ColumnWidths(left=left, right=right, max_left_str_width=max_left_str_width)


def format_pad(tokens: list[str], widths: list[int], spacing: int,
               trailing_comma: bool = True) -> str:
    """Format a pad with column alignment."""
    parts = []
    for col_idx, token in enumerate(tokens):
        if col_idx < len(tokens) - 1:
            padding = max(spacing, widths[col_idx] - len(token) + spacing)
            parts.append(token + "," + " " * padding)
        else:
            parts.append(token + ("," if trailing_comma else ""))
    return "".join(parts)


def format_main_rows(parsed: ParsedLayer, widths: ColumnWidths) -> list[str]:
    """Format the main rows."""
    lines = []
    for r in range(parsed.shape.main_rows):
        left_str = format_pad(parsed.left_pads[r], widths.left, MIN_COL_SPACING)
        right_str = format_pad(parsed.right_pads[r], widths.right, MIN_COL_SPACING)
        gap = max(PAD_GAP, widths.max_left_str_width - len(left_str) + PAD_GAP)
        lines.append(f"{ROW_INDENT}{left_str}{' ' * gap}{right_str}")
    return lines


def format_thumb_row(parsed: ParsedLayer, widths: ColumnWidths) -> str:
    """Format the thumb row: left pad right-aligned, right pad aligned
    with the main rows' right pad."""
    left = parsed.thumb_tokens[:parsed.shape.thumb_per_side]
    right = parsed.thumb_tokens[parsed.shape.thumb_per_side:]

    left_widths = [len(t) for t in left]
    right_widths = [len(t) for t in right]

    left_str = format_pad(left, left_widths, THUMB_SPACING)
    right_str = format_pad(right, right_widths, THUMB_SPACING, trailing_comma=False)

    right_pad_col = len(ROW_INDENT) + widths.max_left_str_width + PAD_GAP
    left_padding = max(0, right_pad_col - PAD_GAP - len(left_str))

    return f"{' ' * left_padding}{left_str}{' ' * PAD_GAP}{right_str}"


def format_layer(parsed: ParsedLayer, widths: ColumnWidths) -> list[str]:
    """Format a single layer."""
    lines = [parsed.block.header]
    lines.extend(format_main_rows(parsed, widths))
    if parsed.shape.thumb_per_side > 0:
        lines.append("")  # empty line before thumbs
        lines.append(format_thumb_row(parsed, widths))
    lines.append("    ),")
    return lines


# ─────────────────────────────────────────────────────────────
# Comparison and display
# ─────────────────────────────────────────────────────────────

@dataclass
class LayerResult:
    """Result of checking one layer."""
    name: str
    original: list[str]
    formatted: list[str]
    has_issues: bool
    error: str | None


def compare_layer(block: LayerBlock, formatted: list[str] | None,
                  lines: list[str], shape: LayoutShape | None) -> LayerResult:
    """Compare a layer block with its formatted version."""
    original = lines[block.start_line:block.end_line + 1]

    if formatted is None:
        if shape is None:
            error = (
                f"unknown layout '{block.layout_name}'. "
                f"Use --main-rows/--cols-per-side or a .qmk-layout-fmt.toml config file"
            )
        else:
            error = f"has {len(block.all_tokens)} tokens, expected {shape.total_keys}"
        return LayerResult(
            name=block.name, original=original, formatted=[],
            has_issues=True, error=error,
        )

    has_issues = (
        len(original) != len(formatted) or
        any(a.rstrip() != b.rstrip() for a, b in zip(original, formatted))
    )

    return LayerResult(
        name=block.name, original=original, formatted=formatted,
        has_issues=has_issues, error=None,
    )


def highlight_diff_spans(line_a: str, line_b: str, color: str) -> str:
    """Return line_a with differing spans highlighted in color."""
    a = line_a.rstrip()
    b = line_b.rstrip()

    prefix_len = 0
    while prefix_len < len(a) and prefix_len < len(b) and a[prefix_len] == b[prefix_len]:
        prefix_len += 1

    suffix_len = 0
    while (suffix_len < len(a) - prefix_len and
           suffix_len < len(b) - prefix_len and
           a[-(suffix_len + 1)] == b[-(suffix_len + 1)]):
        suffix_len += 1

    if prefix_len + suffix_len >= len(a):
        return a

    mid_end = len(a) - suffix_len
    return a[:prefix_len] + color + BOLD + a[prefix_len:mid_end] + RESET + a[mid_end:]


def print_layer_header(name: str, ok: bool):
    """Print a layer separator line."""
    if ok:
        print(f"\n{GREEN}── {name} {'─' * max(1, 60 - len(name) - 4)}{RESET}")
    else:
        print(f"\n{DIM}{'─' * 64}{RESET}")


def print_colored_block(lines_a: list[str], lines_b: list[str], color: str):
    """Print lines_a with differing spans highlighted against lines_b.
    Extra lines (no counterpart) are fully colored."""
    for a, b in zip_longest(lines_a, lines_b, fillvalue=None):
        text = a.rstrip() if a else ""
        if b is None or a is None:
            print(f"    {color}{text}{RESET}")
        elif text != b.rstrip():
            print(f"    {highlight_diff_spans(text, b.rstrip(), color)}")
        else:
            print(f"    {DIM}{text}{RESET}")


def print_layer_diff(result: LayerResult):
    """Print original and corrected layers with highlighted differences."""
    if result.error:
        print(f"  {RED}{result.error}{RESET}")
        return

    if not result.formatted:
        return

    print_colored_block(result.original, result.formatted, RED)
    print()
    print_colored_block(result.formatted, result.original, GREEN)


def print_summary(results: list[LayerResult]):
    """Print a summary line."""
    ok_count = sum(1 for r in results if not r.has_issues)
    fail_count = sum(1 for r in results if r.has_issues)
    issue_lines = sum(
        sum(1 for a, b in zip(r.original, r.formatted) if a.rstrip() != b.rstrip())
        for r in results
        if r.has_issues and r.formatted and len(r.original) == len(r.formatted)
    )

    parts = []
    if ok_count:
        parts.append(f"{GREEN}{ok_count} OK{RESET}")
    if fail_count:
        detail = f" ({issue_lines} lines)" if issue_lines else ""
        parts.append(f"{RED}{fail_count} need fixing{detail}{RESET}")

    print(f"\n{BOLD}{'  '.join(parts)}{RESET}")


def display_results(results: list[LayerResult], show_ok: bool = True):
    """Display layer results with diffs."""
    for result in results:
        if result.has_issues:
            print_layer_header(result.name, ok=False)
            print_layer_diff(result)
        elif show_ok:
            print_layer_header(result.name, ok=True)
    print_summary(results)


# ─────────────────────────────────────────────────────────────
# File processing
# ─────────────────────────────────────────────────────────────

def analyze_file(
    raw_lines: list[str],
    uniform: bool,
    cli_shape: LayoutShape | None,
    config_shapes: dict[str, LayoutShape],
) -> tuple[list[LayerResult], dict]:
    """Parse and compare all layers. Returns (results, replacements)."""
    blocks = find_layer_blocks(raw_lines)

    # Resolve shape and parse each block
    parsed_map: list[tuple[LayerBlock, LayoutShape | None, ParsedLayer | None]] = []
    for block in blocks:
        shape = resolve_shape(block.layout_name, cli_shape, config_shapes)
        parsed = parse_layer_tokens(block, shape) if shape else None
        parsed_map.append((block, shape, parsed))

    valid_layers = [p for _, _, p in parsed_map if p]

    # Compute widths: group by shape for uniform mode
    if uniform and valid_layers:
        by_shape: dict[LayoutShape, list[ParsedLayer]] = {}
        for layer in valid_layers:
            by_shape.setdefault(layer.shape, []).append(layer)
        shape_widths = {shape: compute_widths(layers) for shape, layers in by_shape.items()}
    else:
        shape_widths = {}

    results = []
    replacements = {}

    for block, shape, parsed in parsed_map:
        if parsed:
            if uniform:
                widths = shape_widths[parsed.shape]
            else:
                widths = compute_widths([parsed])
            formatted = format_layer(parsed, widths)
        else:
            formatted = None

        result = compare_layer(block, formatted, raw_lines, shape)
        results.append(result)
        if result.has_issues and formatted:
            replacements[block.start_line] = (block.end_line, formatted)

    return results, replacements


def apply_replacements(raw_lines: list[str], replacements: dict) -> list[str]:
    """Apply formatting replacements to the file lines."""
    new_lines = []
    i = 0
    while i < len(raw_lines):
        if i in replacements:
            end_line, formatted = replacements[i]
            new_lines.extend(formatted)
            i = end_line + 1
        else:
            new_lines.append(raw_lines[i])
            i += 1
    return new_lines


def process_file(
    filepath: str,
    check_only: bool,
    uniform: bool,
    cli_shape: LayoutShape | None,
    config_shapes: dict[str, LayoutShape],
) -> int:
    """Process a keymap file. Returns exit code."""
    with open(filepath, "r") as f:
        content = f.read()
    raw_lines = content.rstrip("\n").split("\n")

    results, replacements = analyze_file(raw_lines, uniform, cli_shape, config_shapes)

    if not results:
        print(f"No LAYOUT blocks found in {filepath}")
        return 0

    if check_only:
        display_results(results, show_ok=True)
        return 1 if any(r.has_issues for r in results) else 0

    if not replacements:
        print(f"{GREEN}No changes needed in {filepath}{RESET}")
        return 0

    display_results(results, show_ok=True)

    passes = 0
    while replacements:
        passes += 1
        raw_lines = apply_replacements(raw_lines, replacements)
        _, replacements = analyze_file(raw_lines, uniform, cli_shape, config_shapes)
        if passes > 5:
            print(f"{RED}Fix did not converge after {passes} passes{RESET}")
            break

    with open(filepath, "w") as f:
        f.write("\n".join(raw_lines) + "\n")

    print(f"\n{BOLD}Fixed in {filepath} ({passes} pass{'es' if passes > 1 else ''}){RESET}")
    return 0


def main():
    parser = argparse.ArgumentParser(
        description="Formatter for QMK keymap.c LAYOUT() blocks.",
    )
    parser.add_argument("file", help="path to keymap.c file")
    parser.add_argument(
        "--check", action="store_true",
        help="check formatting without modifying the file (exit 1 if unformatted)",
    )
    parser.add_argument(
        "--uniform", action="store_true",
        help="all layers share the same column widths (default: each layer aligns independently)",
    )

    shape_group = parser.add_argument_group("layout shape override (applies to all layouts)")
    shape_group.add_argument(
        "--main-rows", type=int, metavar="N",
        help="number of main key rows",
    )
    shape_group.add_argument(
        "--cols-per-side", type=int, metavar="N",
        help="keys per side per row",
    )
    shape_group.add_argument(
        "--thumb-per-side", type=int, metavar="N", default=0,
        help="thumb keys per side (default: 0 = no separate thumb row)",
    )

    args = parser.parse_args()

    cli_shape = None
    if args.main_rows is not None and args.cols_per_side is not None:
        cli_shape = LayoutShape(args.main_rows, args.cols_per_side, args.thumb_per_side)
    elif args.main_rows is not None or args.cols_per_side is not None:
        parser.error("--main-rows and --cols-per-side must be used together")

    filepath = Path(args.file)
    config_shapes = load_config(filepath)

    sys.exit(process_file(args.file, check_only=args.check, uniform=args.uniform,
                          cli_shape=cli_shape, config_shapes=config_shapes))


if __name__ == "__main__":
    main()
