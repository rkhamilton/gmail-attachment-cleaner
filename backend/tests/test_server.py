import base64

import pytest
from fastapi.testclient import TestClient

from gmail_attachment_cleaner.core import Core
from gmail_attachment_cleaner.google import Intercepted
from gmail_attachment_cleaner.server import Broadcaster, ServerConfig, create_app
from gmail_attachment_cleaner.storage import Storage

from .conftest import wait_for
from .fakes import ADDRESS, KEY_FILE, FakeGmail, FakeGoogle, message
from .pictures import jpeg

PORT = 8765
TOKEN = "secret-token"
ORIGIN = f"http://127.0.0.1:{PORT}"


@pytest.fixture
def client(tmp_path):
    gmail = FakeGmail()
    core = Core(Storage(tmp_path), FakeGoogle(), gmail.open, gmail.send)
    app = create_app(core, ServerConfig(port=PORT, token=TOKEN), Broadcaster())
    with TestClient(app, base_url=ORIGIN) as client:
        yield client


def open_session(client):
    response = client.get(f"/api/session?token={TOKEN}", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_health_needs_no_session(client):
    assert client.get("/api/health").json()["app"] == "Gmail Attachment Cleaner"


def test_other_host_names_are_refused(client):
    # A website that points its own name at 127.0.0.1 sends its own name as the host.
    assert client.get("/api/health", headers={"host": f"evil.example:{PORT}"}).status_code == 403


def test_api_needs_the_session_from_the_start_command(client):
    assert client.get("/api/state").status_code == 401
    client.get("/api/session?token=wrong", follow_redirects=False)
    assert client.get("/api/state").status_code == 401
    open_session(client)
    assert client.get("/api/state").json()["view"] == "setup"


def test_a_problem_report_can_be_saved_before_any_account_is_open(client):
    assert client.get("/api/problem-report").status_code == 401
    open_session(client)
    report = client.get("/api/problem-report")
    assert "attachment" in report.headers["content-disposition"]
    assert "Page: setup" in report.text


def test_changes_must_come_from_the_apps_own_page(client):
    open_session(client)
    files = {"file": ("client_secret.json", KEY_FILE, "application/json")}
    assert client.post("/api/key", files=files).status_code == 403
    assert client.post("/api/key", files=files, headers={"origin": "https://evil.example"}).status_code == 403
    assert client.post("/api/key", files=files, headers={"origin": ORIGIN}).json() == {"problem": None}


def test_wrong_key_file_reports_the_problem(client):
    open_session(client)
    files = {"file": ("photo.jpg", b"\xff\xd8", "image/jpeg")}
    assert client.post("/api/key", files=files, headers={"origin": ORIGIN}).json() == {"problem": "not_a_key"}


def test_sign_in_goes_to_google_and_comes_back(client):
    open_session(client)
    client.post(
        "/api/key", files={"file": ("k.json", KEY_FILE, "application/json")}, headers={"origin": ORIGIN}
    )
    response = client.get("/api/sign-in", follow_redirects=False)
    assert response.headers["location"].startswith("https://accounts.example/auth")
    assert f"redirect_uri=http://127.0.0.1:{PORT}/oauth/callback" in response.headers["location"]


def test_sign_in_callback_needs_a_state_the_app_issued(client):
    open_session(client)
    assert client.get("/oauth/callback?state=made-up&code=c", follow_redirects=False).status_code == 303
    state = client.get("/api/state").json()
    assert (state["view"], state["accounts"]) == ("setup", [])


@pytest.fixture
def gmail():
    """An account with a photo, web page and drawing."""
    photo = jpeg(40, 30)
    gmail = FakeGmail(
        [
            message(
                1,
                files=[
                    ("photo.jpg", "image/jpeg", len(photo)),
                    ("page.html", "text/html", 30),
                    ("drawing.svg", "image/svg+xml", 30),
                ],
            )
        ]
    )
    gmail.contents = {
        1: {
            "1": b"Hi",
            "2": base64.b64encode(photo),
            "3": base64.b64encode(b"<b>"),
            "4": base64.b64encode(b"<svg/>"),
        }
    }
    return gmail


@pytest.fixture
def signed_in(tmp_path, gmail):
    """A client signed in to that account, with its emails in the index."""
    core = Core(Storage(tmp_path), FakeGoogle(), gmail.open, gmail.send)
    app = create_app(core, ServerConfig(port=PORT, token=TOKEN), Broadcaster())
    with TestClient(app, base_url=ORIGIN) as client:
        open_session(client)
        client.post(
            "/api/key", files={"file": ("k.json", KEY_FILE, "application/json")}, headers={"origin": ORIGIN}
        )
        state = client.get("/api/sign-in", follow_redirects=False).headers["location"].split("state=")[1]
        client.get(f"/oauth/callback?state={state.split('&')[0]}&code=c", follow_redirects=False)
        wait_for(lambda: client.get("/api/state").json()["view"] == "browse")
        client.headers["x-account-session"] = client.get("/api/state").json()["session"]
        yield client


def test_a_page_still_showing_another_account_is_refused(signed_in):
    photo = first_row(signed_in)["attachments"][0]["id"]
    session = signed_in.headers["x-account-session"]
    signed_in.headers["x-account-session"] = "another"
    headers = {"origin": ORIGIN}
    mark = {"ids": ["10"], "status": "remove"}
    assert signed_in.post("/api/marks", json=mark, headers=headers).status_code == 409
    assert signed_in.post("/api/runs", headers=headers).status_code == 409
    assert signed_in.post("/api/sign-out", headers=headers).status_code == 409
    del signed_in.headers["x-account-session"]
    assert signed_in.post("/api/marks", json=mark, headers=headers).status_code == 409  # it doesn't say
    # A picture's address says it, because the browser asks for that by itself.
    assert signed_in.get(f"/api/attachments/{photo}?session=another").status_code == 409
    assert signed_in.get(f"/api/attachments/{photo}?session={session}").status_code == 200
    state = signed_in.get("/api/state").json()
    assert (state["account"], state["review"]["reviewed"]) == (ADDRESS, 0)


def test_browsing_needs_a_signed_in_account(client):
    open_session(client)
    assert client.post("/api/list", json={}, headers={"origin": ORIGIN}).status_code == 409


def first_row(client) -> dict:
    listed = client.post("/api/list", json={}, headers={"origin": ORIGIN}).json()
    return client.post("/api/rows", json={"ids": listed["ids"]}, headers={"origin": ORIGIN}).json()[0]


def test_list_comes_from_the_index(signed_in):
    listed = signed_in.post("/api/list", json={"sort": "newest"}, headers={"origin": ORIGIN}).json()
    assert listed == {"ids": ["10"], "sizes": [1562]}
    assert [a["name"] for a in first_row(signed_in)["attachments"]] == [
        "photo.jpg",
        "page.html",
        "drawing.svg",
    ]


def test_marking_shows_in_the_state_and_can_be_undone_once(signed_in):
    def post(path, **body):
        return signed_in.post(path, json=body, headers={"origin": ORIGIN})

    marked = post("/api/marks", ids=["10"], status="remove").json()
    assert marked["marked"] == 1
    review = signed_in.get("/api/state").json()["review"]
    assert (review["reviewed"], review["unreviewed"], review["queue"]) == (1, 0, marked["queue"])
    assert post(f"/api/marks/{marked['undo']}/undo").status_code == 204
    assert signed_in.get("/api/state").json()["review"]["reviewed"] == 0
    assert post(f"/api/marks/{marked['undo']}/undo").status_code == 410


def test_pictures_are_shown_but_files_that_could_run_code_are_not(signed_in):
    photo, html, svg = (a["id"] for a in first_row(signed_in)["attachments"])
    response = signed_in.get(f"/api/attachments/{photo}")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["content-security-policy"] == "sandbox"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert signed_in.get(f"/api/attachments/{html}").status_code == 403
    assert signed_in.get(f"/api/attachments/{svg}").status_code == 403


def test_a_file_that_may_not_be_read_right_is_not_offered(signed_in, gmail):
    gmail.contents[1]["2"] += b"\r\nSent from a mailing list"
    photo = first_row(signed_in)["attachments"][0]["id"]
    assert signed_in.get(f"/api/attachments/{photo}").status_code == 422
    saved = signed_in.post(f"/api/attachments/{photo}/save", headers={"origin": ORIGIN})
    assert saved.status_code == 422


def test_a_file_that_something_would_intercept_says_so_and_can_be_tried_again(signed_in, gmail):
    photo = first_row(signed_in)["attachments"][0]["id"]
    load = f"/api/attachments/{photo}/thumbnail"
    gmail.failures = [Intercepted()]
    refused = signed_in.post(load, headers={"origin": ORIGIN})
    assert (refused.status_code, refused.json()["detail"]) == (502, "intercepted")
    assert signed_in.post(load, headers={"origin": ORIGIN}).status_code == 204
    assert signed_in.get(f"/api/thumbnails/{photo}").status_code == 200


def test_thumbnails_are_cached_by_the_browser(signed_in):
    photo = first_row(signed_in)["attachments"][0]["id"]
    assert signed_in.get(f"/api/thumbnails/{photo}").status_code == 404  # not made yet
    signed_in.get(f"/api/attachments/{photo}")  # opening it makes one
    response = signed_in.get(f"/api/thumbnails/{photo}")
    assert response.status_code == 200
    assert "immutable" in response.headers["cache-control"]


def test_remembered_place_round_trips(signed_in):
    place = {"sort": "oldest", "thumbnail_size": "large", "first_email": "12"}
    assert signed_in.put("/api/place", json=place, headers={"origin": ORIGIN}).status_code == 204
    assert signed_in.get("/api/place").json()["first_email"] == "12"


def test_choices_are_remembered_and_files_saved_where_they_say(signed_in, tmp_path, monkeypatch):
    folder = tmp_path / "Chosen"
    folder.mkdir()
    monkeypatch.setattr("gmail_attachment_cleaner.saving.ask_for_folder", lambda: folder)
    changed = signed_in.patch("/api/options", json={"save": True}, headers={"origin": ORIGIN})
    assert changed.status_code == 204
    assert signed_in.post("/api/options/folder", headers={"origin": ORIGIN}).status_code == 204
    state = signed_in.get("/api/state").json()
    assert (state["options"]["save"], state["options"]["folder"]) == (True, str(folder))
    assert state["save_folder"] == str(folder)

    photo = first_row(signed_in)["attachments"][0]["id"]
    saved = signed_in.post(f"/api/attachments/{photo}/save", headers={"origin": ORIGIN}).json()
    assert (folder / saved["folder"] / saved["name"]).read_bytes() == jpeg(40, 30)
    (folder / saved["folder"] / saved["name"]).unlink()
    (folder / saved["folder"]).rmdir()
    folder.rmdir()
    refused = signed_in.post(f"/api/attachments/{photo}/save", headers={"origin": ORIGIN})
    assert (refused.status_code, refused.json()["detail"]) == (507, "folder_gone")


def test_the_daily_limit_can_be_chosen_up_to_all_that_google_publishes(signed_in):
    def choose(percent):
        body = {"percent": percent}
        return signed_in.put("/api/limits", json=body, headers={"origin": ORIGIN}).status_code

    def limits():
        return signed_in.get("/api/state").json()["limits"]

    assert limits() == {"percent": 60, "downloads": 1_500_000_000, "uploads": 300_000_000}
    assert choose(95) == 204
    assert [choose(101), choose(9)] == [422, 422]
    assert limits() == {"percent": 95, "downloads": 2_375_000_000, "uploads": 475_000_000}


def test_the_queue_is_run_shown_in_history_and_undone(signed_in):
    def post(path, **body):
        return signed_in.post(path, json=body, headers={"origin": ORIGIN})

    def ended():
        state = signed_in.get("/api/state").json()
        return state["run"] is None and state["run_ended"]

    assert post("/api/runs").status_code == 409  # nothing is queued
    assert "photo.jpg" in signed_in.get("/api/messages/10/result").json()["text"]
    post("/api/marks", ids=["10"], status="remove")
    assert post("/api/runs").status_code == 204
    wait_for(ended)
    assert ended()["done"] == 1
    assert signed_in.get("/api/state").json()["savings"]["emails"] == 1
    assert post("/api/runs/seen").status_code == 204
    assert signed_in.get("/api/state").json()["run_ended"] is None

    [run] = signed_in.get("/api/runs").json()
    [email] = signed_in.get(f"/api/runs/{run['id']}/emails").json()["emails"]
    assert (run["ended"], run["cleaned"], email["state"], len(email["files"])) == (
        "finished",
        1,
        "cleaned",
        3,
    )
    assert post(f"/api/cleaned/{email['id']}/undo").status_code == 204
    wait_for(ended)
    # A scan follows by itself, so the email is back in the list.
    wait_for(lambda: signed_in.post("/api/list", json={}, headers={"origin": ORIGIN}).json()["ids"] == ["10"])
    assert post(f"/api/runs/{run['id']}/undo").status_code == 409
