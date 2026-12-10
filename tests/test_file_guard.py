"""同名文件保护：备份 / 还原 / 丢弃，以及“没有旧文件”时不乱动。"""

from file_guard import backup_existing, backup_path, drop_backup, restore_backup


def test_new_file_has_no_backup(tmp_path):
    target = tmp_path / "book.pdf"
    assert backup_existing(target) is None
    assert not backup_path(target).exists()


def test_existing_file_is_moved_aside(tmp_path):
    target = tmp_path / "book.pdf"
    target.write_bytes(b"old")
    bak = backup_existing(target)
    assert bak == backup_path(target)
    assert bak.read_bytes() == b"old"
    assert not target.exists()


def test_restore_brings_the_old_file_back(tmp_path):
    target = tmp_path / "book.pdf"
    target.write_bytes(b"old")
    backup_existing(target)
    target.write_bytes(b"broken new")
    assert restore_backup(target) is True
    assert target.read_bytes() == b"old"
    assert not backup_path(target).exists()


def test_restore_is_noop_without_backup(tmp_path):
    target = tmp_path / "book.pdf"
    target.write_bytes(b"only")
    assert restore_backup(target) is False
    assert target.read_bytes() == b"only"


def test_drop_backup_removes_stale_copy(tmp_path):
    target = tmp_path / "book.pdf"
    target.write_bytes(b"old")
    backup_existing(target)
    target.write_bytes(b"new")
    drop_backup(target)
    assert not backup_path(target).exists()
    assert target.read_bytes() == b"new"