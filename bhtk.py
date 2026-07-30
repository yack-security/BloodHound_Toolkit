#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass, replace

from lib import banner, queries
from lib.auth import AuthManager
from lib.client import BloodHoundClient
from lib.collections import CollectionManager
from lib.compose import ComposeManager
from lib.config import Settings, load_settings
from lib.errors import ToolkitError
from lib.operations import Operations
from lib.queries import QueryManager

PRIMARY_ACTIONS = (
    "start_containers",
    "stop_containers",
    "restart_containers",
    "docker_logs",
    "initial_config",
    "change_password",
    "list_databases",
    "current_db",
    "set_database",
    "reset_workspace",
    "clear_database",
    "import_specterops_queries",
    "import_custom_queries",
    "import_custom_icons",
    "delete_all_queries",
    "retrieve_initial_password",
    "create_api_key",
    "verify_access",
    "upload_collection",
    "run_analysis",
    "set_queries_public",
    "status",
    "export_queries",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="BloodHound Toolkit CLI")
    parser.add_argument(
        "--start-containers",
        "-start",
        action="store_true",
        help="Start the Compose stack",
    )
    parser.add_argument(
        "--stop-containers", "-stop", action="store_true", help="Stop the Compose stack"
    )
    parser.add_argument(
        "--restart-containers",
        "-rc",
        action="store_true",
        help="Restart the existing stack",
    )
    parser.add_argument(
        "--docker-logs", "-dl", action="store_true", help="Follow Compose logs"
    )
    parser.add_argument(
        "--initial-config",
        "-init",
        action="store_true",
        help="Initialize or recover credentials",
    )
    parser.add_argument(
        "--change-password",
        "-cp",
        action="store_true",
        help="Change the configured password",
    )
    parser.add_argument(
        "--list-databases",
        "-ldb",
        action="store_true",
        help="List active-store Neo4j databases",
    )
    parser.add_argument(
        "--current-db",
        "-db",
        action="store_true",
        help="Show the selected Neo4j database",
    )
    parser.add_argument(
        "--set-database",
        "-sdb",
        metavar="NAME",
        help="Select or create an isolated BloodHound database workspace",
    )
    parser.add_argument(
        "--reset-workspace",
        action="store_true",
        help="Delete and reinitialize the selected workspace",
    )
    parser.add_argument(
        "--clear-database",
        "-cdb",
        action="store_true",
        help="Clear collected graph and histories",
    )
    parser.add_argument(
        "--import-specterops-queries",
        "-isq",
        action="store_true",
        help="Import SpecterOps queries",
    )
    parser.add_argument(
        "--import-custom-queries",
        "-icq",
        metavar="FILE_OR_URL",
        help="Import query JSON or ZIP",
    )
    parser.add_argument(
        "--import-custom-icons",
        "-ici",
        metavar="FILE_OR_URL",
        help="Synchronize custom node icons",
    )
    parser.add_argument(
        "--old", action="store_true", help="Convert legacy query input used with -icq"
    )
    parser.add_argument(
        "--delete-all-queries",
        "-dq",
        action="store_true",
        help="Delete all saved queries",
    )
    parser.add_argument(
        "--retrieve-initial-password",
        "-rip",
        action="store_true",
        help="Read the newest initial password",
    )
    parser.add_argument(
        "--create-api-key", "-cak", action="store_true", help="Create an API key"
    )
    parser.add_argument(
        "--update-api-key",
        "-uak",
        action="store_true",
        help="Store the key created by -cak",
    )
    parser.add_argument(
        "--verify-access", "-va", action="store_true", help="Verify signed API access"
    )
    parser.add_argument(
        "--upload-collection",
        "-uc",
        metavar="PATH",
        help="Upload JSON, ZIP, or a directory",
    )
    parser.add_argument(
        "--run-analysis", "-ra", action="store_true", help="Start analysis"
    )
    parser.add_argument(
        "--set-queries-public",
        "-sqp",
        action="store_true",
        help="Make every saved query public",
    )
    parser.add_argument(
        "--status", action="store_true", help="Show stack and API health"
    )
    parser.add_argument(
        "--export-queries", metavar="OUTPUT.zip", help="Export saved queries"
    )
    parser.add_argument(
        "--query-scope",
        choices=("owned", "all", "public", "shared"),
        help="Export scope",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Confirm a destructive operation non-interactively",
    )
    parser.add_argument(
        "--proxy",
        metavar="URL",
        help="Use an HTTP(S) proxy for this command",
    )
    parser.add_argument(
        "--no-banner", "-nb", action="store_true", help="Do not show the banner"
    )
    return parser


def validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> str:
    selected = [name for name in PRIMARY_ACTIONS if bool(getattr(args, name))]
    if not selected:
        parser.print_help()
        raise ToolkitError("Select one action")
    if len(selected) > 1:
        parser.error("Select exactly one primary action")
    if args.old and not args.import_custom_queries:
        parser.error("--old requires --import-custom-queries")
    if args.update_api_key and not args.create_api_key:
        parser.error("--update-api-key requires --create-api-key")
    if args.yes and not (
        args.clear_database or args.delete_all_queries or args.reset_workspace
    ):
        parser.error(
            "--yes is only valid with --clear-database, --delete-all-queries, "
            "or --reset-workspace"
        )
    if args.query_scope and not args.export_queries:
        parser.error("--query-scope requires --export-queries")
    return selected[0]


def confirm(message: str, assume_yes: bool) -> None:
    if assume_yes:
        return
    if not sys.stdin.isatty():
        raise ToolkitError(f"{message}; rerun with --yes")
    if input(f"{message}. Type 'yes' to continue: ").strip().lower() != "yes":
        raise ToolkitError("Operation cancelled")


def print_summary(label: str, summary) -> None:
    print(
        f"{label}: created={summary.created}, updated={summary.updated}, "
        f"deleted={summary.deleted}, "
        f"skipped={summary.skipped}, failed={summary.failed}"
    )
    if not summary.successful:
        raise ToolkitError(f"{label} completed with failures")


@dataclass(frozen=True)
class CommandContext:
    args: argparse.Namespace
    settings: Settings
    compose: ComposeManager
    client: BloodHoundClient
    auth: AuthManager
    operations: Operations
    query_manager: QueryManager

    @classmethod
    def build(cls, args: argparse.Namespace):
        settings = load_settings()
        if args.proxy:
            settings = replace(settings, proxy_url=args.proxy)
        compose = ComposeManager(settings)
        client = BloodHoundClient(settings)
        return cls(
            args=args,
            settings=settings,
            compose=compose,
            client=client,
            auth=AuthManager(settings, client, compose),
            operations=Operations(client, compose),
            query_manager=QueryManager(client),
        )


def handle_start(context: CommandContext) -> None:
    context.compose.start(pull=True)
    print("BloodHound stack is ready")


def handle_stop(context: CommandContext) -> None:
    context.compose.stop()
    print("BloodHound stack stopped")


def handle_restart(context: CommandContext) -> None:
    context.compose.restart()
    print("BloodHound stack restarted and ready")


def handle_logs(context: CommandContext) -> None:
    context.compose.logs()


def handle_init(context: CommandContext) -> None:
    credentials = context.auth.authenticate()
    print(f"Initial configuration verified (token {credentials.token_id})")


def handle_change_password(context: CommandContext) -> None:
    password = context.auth.change_password()
    print(f"Password changed, verified, and stored: {password}")


def handle_list_databases(context: CommandContext) -> None:
    for database in context.compose.list_databases():
        marker = "*" if database == context.settings.neo4j_database_name else " "
        print(f"{marker} {database}")


def handle_current_database(context: CommandContext) -> None:
    print(context.settings.neo4j_database_name)


def handle_set_database(context: CommandContext) -> None:
    result = context.compose.switch_database(context.args.set_database)
    if not result.changed:
        print(f"BloodHound workspace already selected: {result.selected}")
        return
    state = (
        "services recreated" if result.services_recreated else "applies on next start"
    )
    print(
        f"BloodHound workspace changed from {result.previous} to {result.selected} "
        f"({state}; PostgreSQL: {result.selected_postgres})"
    )


def handle_reset_workspace(context: CommandContext) -> None:
    workspace = context.settings.neo4j_database_name
    postgres_mount = context.compose.workspace_reset_target()
    confirm(
        f"Permanently reset workspace {workspace!r}: delete every graph node and "
        f"all PostgreSQL application state at {postgres_mount} without a backup",
        context.args.yes,
    )
    result = context.compose.reset_workspace(on_progress=print)

    refreshed_settings = load_settings(context.settings.env_path)
    if context.args.proxy:
        refreshed_settings = replace(refreshed_settings, proxy_url=context.args.proxy)
    refreshed_compose = ComposeManager(refreshed_settings)
    refreshed_client = BloodHoundClient(refreshed_settings)
    try:
        credentials = AuthManager(
            refreshed_settings,
            refreshed_client,
            refreshed_compose,
        ).authenticate()
    except ToolkitError as exc:
        raise ToolkitError(
            f"Workspace {workspace!r} was reset, but initialization failed: "
            f"{exc}. Keep the current containers and run -init to resume"
        ) from exc

    print(
        f"Workspace {result.workspace!r} reset and initialized "
        f"(deleted {result.deleted_nodes} graph nodes; token "
        f"{credentials.token_id})"
    )
    print("Reimport collection data with -uc PATH")


def handle_clear_database(context: CommandContext) -> None:
    confirm(
        "Delete all collected graph data and ingest/data-quality history",
        context.args.yes,
    )
    context.operations.clear_collected_data(on_progress=print)
    print("Collected BloodHound data cleared")


def handle_specterops_queries(context: CommandContext) -> None:
    summary = context.query_manager.import_queries(queries.load_specterops_queries())
    print_summary("SpecterOps query import", summary)


def handle_custom_queries(context: CommandContext) -> None:
    payload = queries.load_custom_queries(context.args.import_custom_queries)
    summary = context.query_manager.import_queries(payload, legacy=context.args.old)
    print_summary("Custom query import", summary)


def handle_custom_icons(context: CommandContext) -> None:
    payload = queries.load_custom_icons(context.args.import_custom_icons)
    print_summary("Custom icon sync", context.query_manager.import_icons(payload))


def handle_delete_queries(context: CommandContext) -> None:
    confirm("Delete every saved query", context.args.yes)
    print_summary("Saved query deletion", context.query_manager.delete_all())


def handle_initial_password(context: CommandContext) -> None:
    print(context.compose.retrieve_initial_password())


def handle_create_key(context: CommandContext) -> None:
    token = context.auth.create_api_key()
    if context.args.update_api_key:
        context.auth.persist_token(token)
        print(f"API key {token.id} created, verified, and stored")
        return
    print(json.dumps({"id": token.id, "key": token.key, "name": token.name}, indent=2))


def handle_verify(context: CommandContext) -> None:
    if not context.operations.verify_access():
        raise ToolkitError("Signed API access failed")
    print("Signed API access verified")


def handle_upload(context: CommandContext) -> None:
    job = CollectionManager(context.client).upload(
        context.args.upload_collection, on_progress=print
    )
    print(f"Collection upload completed (job {job.get('id')})")


def handle_analysis(context: CommandContext) -> None:
    context.operations.run_analysis()
    print("Analysis started")


def handle_public_queries(context: CommandContext) -> None:
    print_summary("Saved query sharing", context.query_manager.set_all_public())


def handle_status(context: CommandContext) -> None:
    status, healthy = context.operations.status()
    print(json.dumps(status, indent=2, default=str))
    if not healthy:
        raise ToolkitError("BloodHound status is unhealthy")


def handle_export_queries(context: CommandContext) -> None:
    output = context.query_manager.export_queries(
        context.args.export_queries, context.args.query_scope or "owned"
    )
    print(f"Saved queries exported to {output}")


HANDLERS: dict[str, Callable[[CommandContext], None]] = {
    "start_containers": handle_start,
    "stop_containers": handle_stop,
    "restart_containers": handle_restart,
    "docker_logs": handle_logs,
    "initial_config": handle_init,
    "change_password": handle_change_password,
    "list_databases": handle_list_databases,
    "current_db": handle_current_database,
    "set_database": handle_set_database,
    "reset_workspace": handle_reset_workspace,
    "clear_database": handle_clear_database,
    "import_specterops_queries": handle_specterops_queries,
    "import_custom_queries": handle_custom_queries,
    "import_custom_icons": handle_custom_icons,
    "delete_all_queries": handle_delete_queries,
    "retrieve_initial_password": handle_initial_password,
    "create_api_key": handle_create_key,
    "verify_access": handle_verify,
    "upload_collection": handle_upload,
    "run_analysis": handle_analysis,
    "set_queries_public": handle_public_queries,
    "status": handle_status,
    "export_queries": handle_export_queries,
}


def run_action(action: str, args: argparse.Namespace) -> int:
    HANDLERS[action](CommandContext.build(args))
    return 0


def main(argv=None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        action = validate_args(parser, args)
        if not args.no_banner:
            banner.generate_banner()
        return run_action(action, args)
    except ToolkitError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt as exc:
        print(str(exc) or "Interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
