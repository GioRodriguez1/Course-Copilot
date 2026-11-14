"""Path confinement (T4): resolve_inside and the repo tools that rely on it.

Every path a model asks for is hostile until proven otherwise. These tests
build a small repo in tmp_path (with a sibling "secret" file outside it) and
check that normal paths resolve while every escape route is refused.
"""

import os

import pytest

from app.core.tools import ToolRefused, repo_tools, resolve_inside


@pytest.fixture
def repo(tmp_path):
    """tmp_path/repo with a few files and a .git dir; tmp_path/secret.txt outside."""
    root = tmp_path / "repo"
    (root / "src" / "pkg").mkdir(parents=True)
    (root / "README.md").write_text("# Project\n")
    (root / "src" / "main.py").write_text("print('hi')\n")
    (root / "src" / "pkg" / "util.py").write_text("X = 1\n")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("[core]\n")
    (tmp_path / "secret.txt").write_text("TOP SECRET\n")
    return root


def _tool(root, name):
    return next(t for t in repo_tools(root) if t.name == name)


# --- normal inputs -----------------------------------------------------------


@pytest.mark.parametrize(
    "relative, expected",
    [
        ("README.md", "README.md"),
        ("src/main.py", "src/main.py"),
        ("src/pkg/util.py", "src/pkg/util.py"),
        ("./src/main.py", "src/main.py"),
        ("src/pkg/../main.py", "src/main.py"),  # ".." that stays inside is fine
        ("src//main.py", "src/main.py"),
        ("src/", "src"),
        ("does/not/exist.txt", "does/not/exist.txt"),  # callers check existence
        (".gitignore", ".gitignore"),  # only the .git folder itself is refused
        ("docs/.github/ci.yml", "docs/.github/ci.yml"),
    ],
)
def test_paths_inside_the_repo_resolve(repo, relative, expected):
    got = resolve_inside(repo, relative)
    assert got == (repo.resolve() / expected)
    assert got.is_absolute()


@pytest.mark.parametrize("relative", ["", ".", "./", "src/.."])
def test_empty_and_dot_mean_the_root(repo, relative):
    assert resolve_inside(repo, relative) == repo.resolve()


def test_root_given_as_string_works(repo):
    assert resolve_inside(str(repo), "README.md") == repo.resolve() / "README.md"


def test_symlink_that_stays_inside_is_allowed(repo):
    os.symlink(repo / "src" / "main.py", repo / "entry.py")
    assert resolve_inside(repo, "entry.py") == (repo / "src" / "main.py").resolve()


def test_root_reached_through_a_symlink(repo, tmp_path):
    """A clone path that itself contains a symlink still confines correctly,
    and the tools can still report paths relative to it."""
    link = tmp_path / "link-to-repo"
    os.symlink(repo, link)
    assert resolve_inside(link, "src/main.py") == (repo / "src/main.py").resolve()
    with pytest.raises(ToolRefused):
        resolve_inside(link, "../secret.txt")
    assert _tool(link, "read_file").handler({"path": "src/main.py"})["path"] == (
        "src/main.py"
    )
    assert "README.md" in _tool(link, "list_files").handler({})["files"]


# --- absolute paths ----------------------------------------------------------


@pytest.mark.parametrize(
    "relative",
    ["/etc/passwd", "//etc/passwd", "/", "\\etc\\passwd", "C:\\Windows", "C:x"],
)
def test_absolute_paths_are_refused(repo, relative):
    with pytest.raises(ToolRefused, match="absolute"):
        resolve_inside(repo, relative)


def test_absolute_path_to_a_file_inside_the_repo_is_still_refused(repo):
    with pytest.raises(ToolRefused, match="absolute"):
        resolve_inside(repo, str(repo / "README.md"))


# --- traversal ---------------------------------------------------------------


@pytest.mark.parametrize(
    "relative",
    [
        "..",
        "../secret.txt",
        "../../etc/passwd",
        "src/../../secret.txt",
        "src/pkg/../../../secret.txt",
        "./../secret.txt",
        "../repo/../secret.txt",
        "../" * 30 + "etc/passwd",
    ],
)
def test_traversal_out_of_the_repo_is_refused(repo, relative):
    with pytest.raises(ToolRefused, match="climbs out"):
        resolve_inside(repo, relative)


def test_traversal_into_a_sibling_with_the_same_prefix_is_refused(repo, tmp_path):
    """`repo-evil` starts with `repo` as a string but is not inside it."""
    (tmp_path / "repo-evil").mkdir()
    (tmp_path / "repo-evil" / "x.txt").write_text("no")
    with pytest.raises(ToolRefused):
        resolve_inside(repo, "../repo-evil/x.txt")


# --- symlinks ----------------------------------------------------------------


def test_file_symlink_leading_out_is_refused(repo, tmp_path):
    os.symlink(tmp_path / "secret.txt", repo / "notes.txt")
    with pytest.raises(ToolRefused, match="symlink"):
        resolve_inside(repo, "notes.txt")


def test_directory_symlink_leading_out_is_refused(repo, tmp_path):
    os.symlink(tmp_path, repo / "src" / "up")
    with pytest.raises(ToolRefused, match="symlink"):
        resolve_inside(repo, "src/up/secret.txt")
    with pytest.raises(ToolRefused, match="symlink"):
        resolve_inside(repo, "src/up")


def test_absolute_system_symlink_is_refused(repo):
    os.symlink("/etc/passwd", repo / "passwd")
    with pytest.raises(ToolRefused):
        resolve_inside(repo, "passwd")


def test_symlink_then_dotdot_is_judged_after_resolution(repo, tmp_path):
    """`link/..` follows the link first: (tmp_path/outside)/.. is tmp_path."""
    (tmp_path / "outside").mkdir()
    os.symlink(tmp_path / "outside", repo / "link")
    with pytest.raises(ToolRefused):
        resolve_inside(repo, "link/../secret.txt")


def test_symlink_loop_is_refused_not_crashed(repo):
    os.symlink(repo / "b", repo / "a")
    os.symlink(repo / "a", repo / "b")
    with pytest.raises(ToolRefused):
        resolve_inside(repo, "a")


# --- .git --------------------------------------------------------------------


@pytest.mark.parametrize(
    "relative",
    [
        ".git",
        ".git/",
        ".git/config",
        "./.git/config",
        "src/../.git/config",
        ".GIT/config",  # case-insensitive file systems
        ".Git/HEAD",
        ".git\\config",
        ".git/../README.md",  # asked for .git, even if it steps back out
        "vendor/lib/.git/config",  # submodule metadata
    ],
)
def test_git_metadata_is_refused(repo, relative):
    with pytest.raises(ToolRefused, match=r"\.git"):
        resolve_inside(repo, relative)


def test_symlink_into_git_is_refused(repo):
    os.symlink(repo / ".git" / "config", repo / "harmless.txt")
    os.symlink(repo / ".git", repo / "meta")
    with pytest.raises(ToolRefused, match=r"\.git"):
        resolve_inside(repo, "harmless.txt")
    with pytest.raises(ToolRefused, match=r"\.git"):
        resolve_inside(repo, "meta/config")


# --- odd input ---------------------------------------------------------------


def test_nul_byte_is_refused(repo):
    with pytest.raises(ToolRefused, match="NUL"):
        resolve_inside(repo, "README.md\x00.png")


def test_non_string_path_is_refused(repo):
    with pytest.raises(ToolRefused, match="string"):
        resolve_inside(repo, ["../etc/passwd"])


def test_refusal_message_is_bounded_and_hides_the_root(repo):
    with pytest.raises(ToolRefused) as exc:
        resolve_inside(repo, "../" * 500)
    message = str(exc.value)
    assert len(message) < 300
    assert str(repo.resolve()) not in message


# --- the repo tools use it ---------------------------------------------------


def test_read_file_reads_inside_and_refuses_escapes(repo, tmp_path):
    read = _tool(repo, "read_file").handler
    assert read({"path": "src/main.py"})["content"] == "print('hi')\n"
    os.symlink(tmp_path / "secret.txt", repo / "notes.txt")
    for bad in ["../secret.txt", "/etc/passwd", ".git/config", "notes.txt"]:
        with pytest.raises(ToolRefused):
            read({"path": bad})


def test_list_files_lists_inside_and_refuses_escapes(repo):
    listing = _tool(repo, "list_files").handler
    files = listing({})["files"]
    assert set(files) == {"README.md", "src/main.py", "src/pkg/util.py"}
    assert listing({"path": "src/pkg"})["files"] == ["src/pkg/util.py"]
    for bad in ["..", "/", ".git"]:
        with pytest.raises(ToolRefused):
            listing({"path": bad})


def test_listing_the_root_never_walks_through_symlinks_or_git(repo, tmp_path):
    """Listing the whole repo must not follow a directory symlink out of it
    or into .git, nor list nested .git metadata. A file symlink that leads
    out may show up by name, but reading it is still refused."""
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "stolen.txt").write_text("TOP SECRET\n")
    os.symlink(tmp_path / "outside", repo / "src" / "up")
    os.symlink(repo / ".git", repo / "meta")
    os.symlink(tmp_path / "secret.txt", repo / "notes.txt")
    (repo / "vendor" / ".git").mkdir(parents=True)
    (repo / "vendor" / ".git" / "HEAD").write_text("ref: refs/heads/main\n")

    files = _tool(repo, "list_files").handler({})["files"]
    assert not any(
        f.startswith(("src/up/", "meta/")) or ".git/" in f or "stolen" in f
        for f in files
    ), files
    with pytest.raises(ToolRefused, match="symlink"):
        _tool(repo, "read_file").handler({"path": "notes.txt"})
