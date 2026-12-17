import os

from fogmode.config import load_env_file


def test_load_env_file_reads_keys_and_skips_comments(tmp_path, monkeypatch):
    monkeypatch.delenv("FOG_TEST_A", raising=False)
    monkeypatch.delenv("FOG_TEST_B", raising=False)
    env = tmp_path / ".env"
    env.write_text(
        "# a comment\n\nFOG_TEST_A=plain\nexport FOG_TEST_B='quoted value'\nnot a pair\n"
    )

    load_env_file(env)

    assert os.environ["FOG_TEST_A"] == "plain"
    assert os.environ["FOG_TEST_B"] == "quoted value"


def test_load_env_file_never_overrides_the_shell(tmp_path, monkeypatch):
    monkeypatch.setenv("FOG_TEST_A", "from shell")
    env = tmp_path / ".env"
    env.write_text("FOG_TEST_A=from file\n")

    load_env_file(env)

    assert os.environ["FOG_TEST_A"] == "from shell"


def test_missing_env_file_is_fine(tmp_path):
    load_env_file(tmp_path / "nope.env")
