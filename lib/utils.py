"""Legacy function API implemented as thin adapters over the toolkit managers."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

from lib.auth import ApiToken, AuthManager, generate_password as _generate_password
from lib.client import BloodHoundClient
from lib.collections import CollectionManager
from lib.compose import ComposeManager
from lib.config import load_settings, update_many
from lib.errors import ApiError, ToolkitError
from lib.operations import Operations

current_dir = os.getcwd()
docker_compose_dir = str(load_settings().compose_dir)


def _components():
    settings = load_settings()
    client = BloodHoundClient(settings)
    compose = ComposeManager(settings)
    return settings, client, compose


def _auth():
    settings, client, compose = _components()
    return AuthManager(settings, client, compose)


def _operations():
    _, client, compose = _components()
    return Operations(client, compose)


def _collections():
    _, client, _ = _components()
    return CollectionManager(client)


def check_is_up():
    _, _, compose = _components()
    try:
        compose.wait_ready(timeout=10, interval=1)
        return True
    except ToolkitError:
        return False


def start_containers():
    _components()[2].start(pull=True)


def stop_containers():
    _components()[2].stop()


def restart_containers():
    _components()[2].restart()


def show_docker_logs():
    _components()[2].logs()


def get_user_info():
    try:
        return _components()[1].get_json("/api/v2/self")["data"]
    except ToolkitError:
        return "Failed to get user info"


def generate_password():
    return _generate_password(16)


def retrieve_initial_password():
    try:
        return _components()[2].retrieve_initial_password()
    except ToolkitError:
        return "No password found"


def login_get_token(method, uri, username, password):
    del method, uri
    manager = _auth()
    try:
        login = manager.login_with(username, password)
    except ApiError as exc:
        if exc.status_code in {400, 401, 403}:
            return [None, None]
        raise
    update_many(
        {"MUST_CHANGE_PASSWORD": "yes" if login.auth_expired else "no"},
        manager.settings.env_path,
    )
    return [login.user_id, login.session_token, login.auth_expired]


def change_password(method, uri, bearer_token, current_password, new_password):
    _, client, _ = _components()
    return client.request(
        method,
        uri,
        json_body={
            "current_secret": current_password,
            "needs_password_reset": False,
            "secret": new_password,
        },
        expected=None,
        auth="bearer",
        bearer_token=bearer_token,
    )


def change_password_api():
    try:
        return _auth().change_password()
    except ToolkitError:
        return "Failed to change password"


def change_initial_password(
    BH_NEW_PASS_TEMP, user_id, bearer_token, BH_INIT_PASS
):
    change_password(
        "PUT",
        f"/api/v2/bloodhound-users/{user_id}/secret",
        bearer_token,
        BH_INIT_PASS,
        BH_NEW_PASS_TEMP,
    )
    return BH_NEW_PASS_TEMP


def create_initial_api_key(bearer_token, user_id, token_name):
    return _components()[1].post_json(
        "/api/v2/tokens",
        {"token_name": token_name, "user_id": user_id},
        expected=(200,),
        auth="bearer",
        bearer_token=bearer_token,
    )


def create_api_key(token_name="New Token from BHTK"):
    token = _auth().create_api_key(token_name)
    return {"id": token.id, "key": token.key, "name": token.name}


def update_env_api_key(api_key_response):
    data = api_key_response["data"]
    token = ApiToken(str(data["id"]), str(data["key"]), str(data["name"]))
    _auth().persist_token(token)
    return [token.id, token.key, token.name]


def list_neo4j_databases(
    neo4j_data_dir=os.path.join(os.getcwd(), "data", "neo4j-data")
):
    settings, _, _ = _components()
    manager = ComposeManager(
        replace(settings, neo4j_data_mount=Path(neo4j_data_dir).resolve())
    )
    return manager.list_databases()


def get_current_db():
    return load_settings().neo4j_database_name


def set_current_db(db_name):
    return _components()[2].switch_database(db_name).selected


def clear_inject_history():
    try:
        _operations().clear_ingest_history()
        return "Database cleared"
    except ToolkitError:
        return "Failed to clear database"


def delete_all_data():
    try:
        _operations().clear_collected_data()
        return "All data deleted"
    except ToolkitError:
        return "Failed to delete all data"


def run_analysis():
    try:
        _operations().run_analysis()
        return "Analysis started"
    except ToolkitError:
        return "Failed to start analysis"


def datapipe_status():
    try:
        return _operations().datapipe_status()
    except ToolkitError:
        return "Failed to get datapipe status"


def initialize_upload():
    try:
        return _collections().start()
    except ToolkitError:
        return "Failed to initialize upload"


def end_upload(upload_id):
    try:
        _collections().end(upload_id)
        return "Upload ended"
    except ToolkitError:
        return "Failed to end upload"


def upload_file(upload_id, data):
    try:
        _collections().upload_data(upload_id, data)
        return "File uploaded"
    except ToolkitError:
        return "Failed to upload file"


def upload_file_process(upload_id, data_path):
    manager = _collections()
    try:
        manager.upload_to(upload_id, data_path, on_progress=print)
        manager.end(upload_id)
        return "File upload process completed"
    except ToolkitError as exc:
        try:
            manager.end(upload_id)
        except ToolkitError:
            pass
        return f"Failed to upload file: {exc}"


def get_latest_upload_data():
    try:
        return _collections().latest_job()
    except ToolkitError:
        return "Failed to get upload status"


def check_upload_file_status(data):
    return {"status": CollectionManager.classify_status(data["status"])}


def wait_for_upload_complete():
    manager = _collections()
    latest = manager.latest_job()
    return manager.wait(latest["id"], interval=15, on_progress=print)
