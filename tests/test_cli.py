from g2f.cli import build_parser

def test_subcommands():
    p = build_parser()
    for cmd in ("prepare", "convert", "config", "files", "verify"):
        assert p.parse_args([cmd] + {
            "prepare": ["dump.pgdump"], "convert": ["--app-ini", "a.ini", "--repo-root", "r"],
            "config": ["a.ini", "--db-host", "h", "--db-name", "n", "--db-user", "u", "--db-passwd-file", "p"],
            "files": ["g", "f"], "verify": ["--gitea-url", "http://g", "--forgejo-url", "http://f",
                                            "--gitea-token-file", "gt", "--forgejo-token-file", "ft"],
        }[cmd]).cmd == cmd
    a = p.parse_args(["verify", "--gitea-url", "http://g", "--forgejo-url", "http://f", "--gitea-token-file", "gt",
                      "--forgejo-token-file", "ft", "--forgejo-dsn", "dbname=x", "--xorm-sql", "g.sql"])
    assert (a.forgejo_dsn, str(a.xorm_sql)) == ("dbname=x", "g.sql")


def test_verify_refuses_remote_hosts_and_empty_tokens(tmp_path, capsys):
    from g2f.cli import main
    tok = tmp_path / "t"
    tok.write_text("\n")
    base = ["verify", "--gitea-token-file", str(tok), "--forgejo-token-file", str(tok)]
    assert main(base + ["--gitea-url", "https://git.example.org", "--forgejo-url", "http://127.0.0.1:3000"]) == 1
    assert "git.example.org" in capsys.readouterr().err
    assert main(base + ["--gitea-url", "http://localhost:3001", "--forgejo-url", "http://127.0.0.1:3000"]) == 1
    assert "empty" in capsys.readouterr().err


def test_convert_takes_a_secret_key_file():
    a = build_parser().parse_args(["convert", "--app-ini", "a.ini", "--repo-root", "r", "--secret-key-file", "k"])
    assert str(a.secret_key_file) == "k"
    assert build_parser().parse_args(["convert", "--app-ini", "a.ini", "--repo-root", "r"]).secret_key_file is None


def one_error_line(capsys):
    err = capsys.readouterr().err
    assert "Traceback" not in err and err.count("\n") == 1, err
    return err


def test_no_work_directory(monkeypatch, capsys):
    from g2f.cli import main
    monkeypatch.delenv("G2F_WORK", raising=False)
    assert main(["prepare", "x.pgdump"]) == 1
    assert "G2F_WORK" in one_error_line(capsys)


def test_prepare_refuses_missing_and_wrong_dumps(tmp_path, capsys):
    from g2f.cli import main
    work = ["--work", str(tmp_path / "w")]
    assert main([*work, "prepare", str(tmp_path / "missing")]) == 1
    assert "missing" in one_error_line(capsys)
    for content in (b"-- plain sql", b"PGDMP", b"PGDMP\x01\x0e\x00\x04\x08\x01"):
        (tmp_path / "d").write_bytes(content)
        assert main([*work, "prepare", str(tmp_path / "d")]) == 1
        assert "custom format" in one_error_line(capsys)


def test_commands_before_prepare_say_so(tmp_path, capsys):
    from g2f.cli import main
    work = ["--work", str(tmp_path / "w")]
    assert main([*work, "convert", "--app-ini", "a.ini", "--repo-root", "r"]) == 1
    assert "run g2f prepare first" in one_error_line(capsys)
    assert main([*work, "files", "g", "f"]) == 1
    assert "run g2f prepare first" in one_error_line(capsys)
    (tmp_path / "w" / "state.json").write_text("{")
    assert main([*work, "files", "g", "f"]) == 1
    assert "damaged" in one_error_line(capsys)


def test_failed_program_hides_row_values(monkeypatch, capsys):
    import subprocess
    from g2f import commands

    def fail(args):
        raise subprocess.CalledProcessError(1, ["podman", "exec", "c", "pg_restore"], stderr=b"pg_restore: error: bad\n"
                                            b"DETAIL:  Key (email)=(a@b)\nCONTEXT:  COPY user, line 1: secret\n")
    monkeypatch.setitem(commands.HANDLERS, "prepare", fail)
    assert commands.run(build_parser().parse_args(["prepare", "x"])) == 1
    err = capsys.readouterr().err
    assert "pg_restore ended with exit code 1" in err and "error: bad" in err
    assert "a@b" not in err and "secret" not in err
