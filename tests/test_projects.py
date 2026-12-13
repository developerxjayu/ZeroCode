import pytest

from zerocode.projects import ProjectError, create_project, delete_project, resolve_inside
from zerocode.storage import Store


@pytest.fixture
def store(home):
    return Store(home / ".zerocode")


@pytest.mark.parametrize("name", ["", "..", "../x", "a/b", ".hidden", "x" * 80, "end."])
def test_unsafe_names_are_rejected(store, home, name):
    with pytest.raises(ProjectError):
        create_project(store, str(home / "Projects"), name)


def test_create_reopen_and_delete(store, home):
    project = create_project(store, str(home / "Projects"), "Game", "a game")
    with pytest.raises(ProjectError):
        create_project(store, str(home / "Projects"), "game")
    session = store.create_session(project.path, "build", project.id)
    store.add_message(session.id, "user", {"role": "user", "content": "x"})
    assert Store(home / ".zerocode").projects()[0].description == "a game"
    delete_project(store, project, str(home / "Projects"), delete_files=True)
    assert not store.projects() and not store.sessions() and (home / "Projects").is_dir()
    assert store.messages(session.id) == []


def test_never_deletes_outside_the_workspace(store, home, tmp_path):
    keep = tmp_path / "keep"
    keep.mkdir()
    project = store.add_project("Outside", "", str(keep))
    with pytest.raises(ProjectError):
        delete_project(store, project, str(home / "Projects"), delete_files=True)
    assert keep.exists() and store.projects()


def test_resolve_inside(home, project):
    (project / "out").symlink_to(home)
    for bad in ("../x", "/etc/passwd", "out/y"):
        with pytest.raises(ProjectError):
            resolve_inside(project, bad)


def test_existing_folder_is_adopted_but_never_deleted(store, home):
    folder = home / "Projects" / "Mine"
    folder.mkdir(parents=True)
    (folder / "work.txt").write_text("years of work")
    project = create_project(store, str(home / "Projects"), "Mine")
    assert project.adopted
    with pytest.raises(ProjectError, match="already had files"):
        delete_project(store, project, str(home / "Projects"), delete_files=True)
    assert (folder / "work.txt").exists()
