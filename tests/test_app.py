import pytest

from app import create_app
from app.config import Config, ConfigError

ENV = {
    "ND_URL": "http://nd.local:4533/",
    "ND_USER": "u",
    "ND_PASS": "p",
}


def test_config_reads_env_and_strips_trailing_slash():
    cfg = Config.from_env(ENV)
    assert cfg.navidrome_url == "http://nd.local:4533"
    assert cfg.state_dir == "./data"


@pytest.mark.parametrize("key", list(ENV))
def test_config_fails_fast_when_missing(key):
    env = {k: v for k, v in ENV.items() if k != key}
    with pytest.raises(ConfigError, match=key):
        Config.from_env(env)


def test_healthz():
    from app.version import __version__

    client = create_app(Config.from_env(ENV)).test_client()
    assert client.get("/healthz").json == {"status": "ok", "version": __version__}


def test_stream_url_is_direct_raw_and_authenticated():
    from app import navidrome

    url = navidrome.stream_url(navidrome.make_client(Config.from_env(ENV)), "song1")
    assert url.startswith("http://nd.local:4533/rest/stream.view?")
    for part in ("id=song1", "format=raw", "u=u", "t=", "s="):
        assert part in url


def test_cover_proxy(monkeypatch):
    class R:
        ok = True
        content = b"IMG"
        headers = {"Content-Type": "image/jpeg"}

    seen = {}

    def fake_get(url, params, timeout):
        seen.update(url=url, params=params)
        return R()

    monkeypatch.setattr("app.navidrome._covers.get", fake_get)
    resp = create_app(Config.from_env(ENV)).test_client().get("/cover/c1?size=300")
    assert resp.data == b"IMG" and resp.mimetype == "image/jpeg"
    assert "max-age" in resp.headers["Cache-Control"]
    assert seen["url"] == "http://nd.local:4533/rest/getCoverArt"
    assert seen["params"]["id"] == "c1" and seen["params"]["size"] == 300
    assert "p" not in seen["params"].values()  # password is never sent, only token+salt


def _docker_gunicorn_args():
    """The Dockerfile's gunicorn command, parsed by gunicorn itself (a typo there once stopped the image
    from starting: "--threads 16--no-control-socket")."""
    import json
    import shlex
    from pathlib import Path

    from gunicorn.config import Config as GunicornConfig

    dockerfile = (Path(__file__).parent.parent / "Dockerfile").read_text()
    cmd = json.loads(next(l for l in dockerfile.splitlines() if l.startswith("CMD "))[4:])
    words = shlex.split(cmd[-1].replace("${PORT}", "8000"))
    assert words[:2] == ["exec", "gunicorn"]
    return GunicornConfig().parser().parse_args(words[2:])


def test_docker_command_is_valid_for_gunicorn():
    args = _docker_gunicorn_args()
    assert args.workers == 1 and args.args == ["app.wsgi:app"]  # one worker: the player lives in memory


def test_covers_reuse_connections_and_the_pool_matches_the_server_threads():
    from app import navidrome

    pool = navidrome._covers.get_adapter("http://nd.local:4533")._pool_maxsize
    assert pool == _docker_gunicorn_args().threads


def test_cover_404_when_navidrome_returns_non_image(monkeypatch):
    class R:
        ok = True
        content = b"{}"
        headers = {"Content-Type": "application/json"}

    monkeypatch.setattr("app.navidrome._covers.get", lambda *a, **k: R())
    assert create_app(Config.from_env(ENV)).test_client().get("/cover/nope").status_code == 404
