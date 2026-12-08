import argparse
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from hinting_diff import __version__
from hinting_diff.git import save_fonts_at_commit
from hinting_diff.matching import match_fonts
from hinting_diff.page import write_hinting_page, write_index_page
from hinting_diff.screenshot import (
    DEFAULT_PPEMS,
    DEFAULT_SIZES,
    DEFAULT_TEXT,
    open_browser,
    take_screenshots,
    write_screenshot_list,
)

_USAGE = """
  %(prog)s [-h] [-o OUT] [--old-names FILE] [--screenshot ...] [--version] BEFORE AFTER
  %(prog)s [-h] [-o OUT] [--old-names FILE] [--screenshot ...] [--version] -fb FONT [FONT ...] -fa FONT [FONT ...]
  %(prog)s [-h] [-o OUT] [--old-names FILE] [--screenshot ...] [--version] AFTER [AFTER ...] --commit [REF]"""


@dataclass(frozen=True)
class _ScreenshotOptions:
    sizes: tuple[int, int]
    ppems: list[int]
    text: str


def _size_range(value: str) -> tuple[int, int]:
    # e.g. "9-24"
    match = re.fullmatch(r"(\d+)-(\d+)", value)
    if not match or not 1 <= int(match[1]) <= int(match[2]) <= 200:
        raise argparse.ArgumentTypeError(
            f"{value!r} isn't a range of sizes from 1 to 200 ppem, e.g. 9-24"
        )
    return int(match[1]), int(match[2])


def _ppem(value: str) -> int:
    # The page's font sizes
    if not value.isdigit() or not (8 <= int(value) <= 64 or int(value) in (72, 96)):
        raise argparse.ArgumentTypeError(f"{value!r} isn't 8-64, 72 or 96 ppem")
    return int(value)


def _warn(message: str) -> None:
    print(f"hinting-diff: warning: {message}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hinting-diff",
        usage=_USAGE,
        description=(
            "Write pages to compare the TrueType hinting of two versions of fonts. "
            "Give the old and new font, or folders of them, or several fonts with "
            "-fb and -fa: fonts are matched by their file names. Or give the new "
            "fonts, or folders of them, in a git repository, with --commit to compare "
            "them with the fonts at the same paths in a commit. Browsers only apply "
            "TrueType hinting on Windows, so open the pages on Windows, or take "
            "screenshots of them there with --screenshot."
        ),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        metavar="BEFORE AFTER",
        help="the old and the new font (TTF), or folders of fonts. With --commit, "
        "the new fonts or folders",
    )
    parser.add_argument(
        "-fb",
        "--fonts-before",
        nargs="+",
        type=Path,
        default=[],
        metavar="FONT",
        help="the old fonts (TTF), or folders of fonts",
    )
    parser.add_argument(
        "-fa",
        "--fonts-after",
        nargs="+",
        type=Path,
        default=[],
        metavar="FONT",
        help="the new fonts (TTF), or folders of fonts",
    )
    parser.add_argument(
        "--commit",
        nargs="?",
        const="HEAD",
        metavar="REF",
        help="compare the new fonts with the fonts at the same paths in this commit, "
        "e.g. HEAD~1 or a tag (default: HEAD, the last commit)",
    )
    parser.add_argument(
        "-o",
        "--out",
        "--output",
        dest="output",
        metavar="OUT",
        type=Path,
        default=Path("hinting-diff"),
        help="folder for the pages and copies of the fonts (default: hinting-diff)",
    )
    parser.add_argument(
        "--old-names",
        type=Path,
        metavar="FILE",
        help="a text file of renamed glyphs, each on a line with its old and new "
        'name, e.g. "Ahoi Ahookabove", to show them in the same place in the old and '
        "the new font. If several old glyphs became one, give each on a line: the "
        "first is shown with it. Lines starting with # are skipped. Glyphs are "
        "matched by name, and by Unicode value, too",
    )
    screenshot_group = parser.add_argument_group(
        "screenshots",
        "Take screenshots of each page in the old and the new font, in OUT/screenshots, "
        "with a screenshots.json file that lists them and whether they changed. Needs "
        'the "screenshot" extra, and only shows the hinting on Windows.',
    )
    screenshot_group.add_argument(
        "--screenshot",
        action="store_true",
        help="take screenshots of the pages",
    )
    screenshot_group.add_argument(
        "--screenshot-sizes",
        type=_size_range,
        default=DEFAULT_SIZES,
        metavar="MIN-MAX",
        help="sizes of the sample text's waterfall, in ppem "
        f"(default: {DEFAULT_SIZES[0]}-{DEFAULT_SIZES[1]})",
    )
    screenshot_group.add_argument(
        "--screenshot-ppem",
        nargs="+",
        type=_ppem,
        default=list(DEFAULT_PPEMS),
        metavar="PPEM",
        help="sizes of the glyphs, in ppem "
        f"(default: {' '.join(map(str, DEFAULT_PPEMS))})",
    )
    screenshot_group.add_argument(
        "--screenshot-text",
        default=DEFAULT_TEXT,
        metavar="TEXT",
        help='the sample text: "all" (every character the new font encodes), '
        f'"basic" (Basic Latin) or your own text (default: {DEFAULT_TEXT})',
    )
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)
    old_names = _read_old_names(parser, args.old_names) if args.old_names else None
    screenshot_options = (
        _ScreenshotOptions(
            args.screenshot_sizes, args.screenshot_ppem, args.screenshot_text
        )
        if args.screenshot
        else None
    )

    if args.commit is not None:
        if args.fonts_before:
            parser.error("give the new fonts with --commit, not -fb")
        after_paths = [*args.paths, *args.fonts_after]
        if not after_paths:
            # e.g. `--commit fonts/`, where the folder is taken as the commit
            if Path(args.commit).exists():
                parser.error(
                    f"{args.commit} was taken as the commit: give the fonts before "
                    f"--commit, e.g. {args.commit} --commit"
                )
            parser.error("the new fonts are needed")
        with tempfile.TemporaryDirectory() as temp_folder:
            try:
                before_paths = save_fonts_at_commit(
                    after_paths, args.commit, Path(temp_folder)
                )
            except (FileNotFoundError, ValueError) as error:
                parser.error(str(error))
            return _write_pages(
                parser,
                before_paths,
                after_paths,
                args.output,
                args.commit,
                screenshot_options,
                old_names,
            )
    if args.paths:
        if args.fonts_before or args.fonts_after:
            parser.error("give BEFORE AFTER or -fb and -fa, not both")
        if len(args.paths) != 2:
            parser.error(
                "give one old and one new font or folder, or several fonts with "
                "-fb and -fa, e.g. -fb old/*.ttf -fa new/*.ttf"
            )
        before_paths, after_paths = [args.paths[0]], [args.paths[1]]
    elif args.fonts_before and args.fonts_after:
        before_paths, after_paths = args.fonts_before, args.fonts_after
    else:
        parser.error("the old and the new fonts are needed")
    return _write_pages(
        parser,
        before_paths,
        after_paths,
        args.output,
        None,
        screenshot_options,
        old_names,
    )


def _read_old_names(
    parser: argparse.ArgumentParser, path: Path
) -> dict[str, list[str]]:
    """
    Reads a text file of renamed glyphs, each on a line with its old and new name,
    separated by spaces or tabs, and returns their old names by their new name, in
    the file's order: a new glyph that several old glyphs became is on a line for
    each. Empty lines and lines starting with "#" are skipped.
    """
    try:
        lines = path.read_text("utf-8").splitlines()
    except (OSError, ValueError) as error:
        parser.error(f"can't read {path}: {error}")
    old_names: dict[str, list[str]] = {}
    for line_number, line in enumerate(lines, start=1):
        names = line.split()
        if not names or names[0].startswith("#"):
            continue
        if len(names) != 2:
            parser.error(
                f"line {line_number} of {path} should have a glyph's old and new name, "
                f'e.g. "Ahoi Ahookabove": {line.strip()}'
            )
        old_name, new_name = names
        new_old_names = old_names.setdefault(new_name, [])
        if old_name in new_old_names:
            parser.error(
                f"line {line_number} of {path} repeats an earlier line: {line.strip()}"
            )
        new_old_names.append(old_name)
    return old_names


def _write_pages(
    parser: argparse.ArgumentParser,
    before_paths: list[Path],
    after_paths: list[Path],
    output_path: Path,
    commit: str | None = None,
    screenshot_options: _ScreenshotOptions | None = None,
    old_names: dict[str, list[str]] | None = None,
) -> int:
    """
    Writes a page for each old and new font with the same name, and an index page
    if there are several, and takes screenshots of them with `screenshot_options`.
    Returns the command's exit code.
    """
    try:
        font_match = match_fonts(before_paths, after_paths)
    except (FileNotFoundError, ValueError) as error:
        parser.error(str(error))
    if commit is None:
        for before_path in font_match.only_before:
            _warn(f"{before_path} has no new font with the same name, so it's skipped")
        for after_path in font_match.only_after:
            _warn(f"{after_path} has no old font with the same name, so it's skipped")
        if not font_match.pairs:
            parser.error("none of the old and new fonts have the same file names")
    else:
        for before_path in font_match.only_before:
            _warn(f"{before_path.name} was in {commit} but isn't now, so it's skipped")
        for after_path in font_match.only_after:
            _warn(f"{after_path} wasn't in {commit}, so it's skipped")
        if not font_match.pairs:
            parser.error(f"none of the fonts were in {commit}")

    # A font that can't be read doesn't stop the other fonts' pages
    page_paths: list[Path] = []
    for before_path, after_path in font_match.pairs:
        try:
            page_paths.append(
                write_hinting_page(
                    before_path, after_path, output_path, old_names=old_names
                )
            )
        except Exception as error:  # noqa: BLE001
            print(f"hinting-diff: error: {after_path.name}: {error}", file=sys.stderr)
        else:
            print(page_paths[-1])
    if len(page_paths) > 1:
        print(write_index_page(page_paths, output_path))
    ok = len(page_paths) == len(font_match.pairs)
    if screenshot_options is not None and page_paths:
        ok = _take_screenshots(page_paths, output_path, screenshot_options) and ok
    return 0 if ok else 1


def _take_screenshots(
    page_paths: list[Path], output_path: Path, options: _ScreenshotOptions
) -> bool:
    """
    Takes screenshots of the pages, prints the paths of the new font's ones that
    changed, and the list of screenshots. Returns whether it worked.
    """
    if sys.platform != "win32":
        _warn(
            "browsers only apply TrueType hinting on Windows, so the screenshots "
            "don't show it"
        )
    screenshots_path = output_path / "screenshots"
    screenshots = []
    try:
        with open_browser() as browser:
            for page_path in page_paths:
                screenshots += take_screenshots(
                    page_path,
                    screenshots_path,
                    browser,
                    sizes=options.sizes,
                    ppems=options.ppems,
                    text=options.text,
                )
    except (ImportError, RuntimeError) as error:
        print(f"hinting-diff: error: {error}", file=sys.stderr)
        return False
    changed = [screenshot for screenshot in screenshots if screenshot.changed]
    for screenshot in changed:
        print(screenshot.new)
    print(write_screenshot_list(screenshots, screenshots_path))
    print(
        f"{len(changed)} of {len(screenshots)} screenshots changed",
        file=sys.stderr,
    )
    return True


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
