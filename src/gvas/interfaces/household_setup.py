"""Set up a household for the counter display.

    gvas-household-setup create --name "Cam & Emily"           # prints the id
    gvas-household-setup member --household <uuid> --name Cam --color "#1d6b8f" \
        --work-blocks --ring-rank 2
    gvas-household-setup member --household <uuid> --name Family --group --ring-rank 0
    gvas-household-setup connect-url --household <uuid>        # family account signs in
    gvas-household-setup display-link --household <uuid> --label "Kitchen iPad"
    gvas-household-setup links --household <uuid>
    gvas-household-setup revoke --household <uuid> --link <uuid>
    gvas-household-setup consent --household <uuid> --member Cam --phone +1... \
        --source "Cameron, in person"        # Mom Bot may text this member
    gvas-household-setup consent --household <uuid> --member Cam --revoke
    gvas-household-setup house-list --household <uuid> --file house.json \
        --city Springfield --state CA        # the household's own house jobs
    gvas-household-setup oma-words --household <uuid> --file words.json  # its own words
    gvas-household-setup connector-code --household <uuid> --label Claude  # one assistant
    gvas-household-setup connector-links --household <uuid>
    gvas-household-setup connector-revoke --household <uuid> --link <uuid>
    gvas-household-setup connector-allow --household <uuid> --chores on --shopping off
    gvas-household-setup pilot-invite --name "Lee family"     # pilot service only
    gvas-household-setup pilot-families
    gvas-household-setup pilot-remove --family <id> --confirm "Lee family"  # deletes it all

Members are named exactly like the family account's Google calendars; the
sign-in finds each calendar by that name. Vacation rings nest outer to
inner by --ring-rank (lowest outermost); work rings sit inside them.
"""

import argparse
import asyncio
import json
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from gvas.config import GoogleCalendarSettings, ObjectStorageSettings, PilotSettings, Settings
from gvas.domain.owner import CalendarConnectError
from gvas.infrastructure.db import create_engine, create_session_factory
from gvas.infrastructure.household_google import household_connect_url
from gvas.infrastructure.models import Business
from gvas.infrastructure.object_storage import R2PictureStore
from gvas.infrastructure.web_push import new_vapid_key
from gvas.pilot.families import SIGNUP_DAYS, PilotFamilies
from gvas.pilot.removal import FamilyRemovalError, PilotRemoval
from gvas.scheduling.household.approvals import ApprovalError, HouseholdApprovals
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.connector import TOPICS, HouseholdConnector
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.house import HouseError, HouseholdHouse
from gvas.scheduling.household.house_list import house_list_of
from gvas.scheduling.household.reminders import HouseholdReminders, ReminderError
from gvas.scheduling.household.weather import HomePlace, HouseholdWeather
from gvas.scheduling.household.words import HouseholdWords, WordsError, kept_words_of


async def _run(arguments: argparse.Namespace) -> None:
    if arguments.command == "push-key":
        private, public = new_vapid_key()
        print(f"GVAS_HOUSEHOLD_PUSH_VAPID_PRIVATE_KEY={private}")
        print(f"public key {public}")
        print("Set the private key on the web and worker services; it isn't shown again.")
        return
    if arguments.command.startswith("pilot-") and not PilotSettings().enabled:
        raise SystemExit("pilot commands run only on the pilot service (GVAS_PILOT_ENABLED)")
    engine = create_engine(Settings().database_url)
    try:
        sessions = create_session_factory(engine)
        if arguments.command == "pilot-invite":
            invite = await PilotFamilies(sessions).invite(
                arguments.name, time_zone=arguments.time_zone
            )
            site = PilotSettings().site_url.rstrip("/")
            print(f"family {arguments.name}: {invite.business_id}")
            if site:
                signup = f"{site}/pilot/join#{invite.code}"
                print(f"signup link (works once, for {SIGNUP_DAYS} days): {signup}")
            else:
                print(f"signup code (works once, for {SIGNUP_DAYS} days): {invite.code}")
            print("Send it only to that family; it isn't shown again.")
            return
        if arguments.command == "pilot-families":
            for family in await PilotFamilies(sessions).families():
                joined = f"joined {family.joined_at:%b %d}" if family.joined_at else "not joined"
                paid = family.payment_status or "not paid"
                print(f"{family.business_id}  {family.name}  ({joined}, {paid})")
            return
        if arguments.command == "pilot-remove":
            storage = ObjectStorageSettings()
            try:
                removed = await PilotRemoval(sessions).remove_family(
                    UUID(arguments.family),
                    confirm=arguments.confirm,
                    pictures=R2PictureStore(storage) if storage.is_configured else None,
                )
            except (FamilyRemovalError, ValueError) as error:
                raise SystemExit(str(error)) from error
            print(f"Deleted {removed.name}: every member, event, list, text and setting, and "
                  f"{removed.pictures} pictures. Backups age out within 30 days.")  # fmt: skip
            return
        if arguments.command == "create":
            now = datetime.now(UTC)
            household_id = uuid4()
            async with sessions() as session, session.begin():
                session.add(
                    Business(
                        id=household_id, slug=f"household-{household_id.hex[:12]}",
                        name=arguments.name, created_at=now, updated_at=now,
                    )
                )  # fmt: skip
            print(f"household {household_id}")
            return
        household_id = UUID(arguments.household)
        if arguments.command == "member":
            member_id = await HouseholdCalendar(sessions).add_member(
                household_id,
                name=arguments.name,
                time_zone=arguments.time_zone,
                color=arguments.color,
                is_group=arguments.group,
                ring_rank=arguments.ring_rank,
                work_blocks=arguments.work_blocks,
            )
            print(f"member {arguments.name}: {member_id}")
            return
        if arguments.command == "house-list":
            try:
                text = await asyncio.to_thread(Path(arguments.file).read_text, encoding="utf-8")
                house = house_list_of(json.loads(text))
                await HouseholdHouse(sessions).load_list(
                    household_id, house, city=arguments.city, state=arguments.state
                )
            except (OSError, ValueError, HouseError) as error:
                raise SystemExit(str(error)) from error
            print(f"kept {len(house.items)} house jobs; pros are looked up near "
                  f"{arguments.city}, {arguments.state}")  # fmt: skip
            return
        if arguments.command == "oma-words":
            try:
                text = await asyncio.to_thread(Path(arguments.file).read_text, encoding="utf-8")
                raw = json.loads(text)
                if raw is None:
                    raise WordsError("the file must hold 'version' and 'swaps', not null")
                kept = kept_words_of(raw)
                await HouseholdWords(sessions).keep(household_id, kept)
            except (OSError, ValueError) as error:
                raise SystemExit(str(error)) from error
            print(f"kept {len(kept)} of the household's own words for Oma")
            return
        if arguments.command == "home":
            place = HomePlace(arguments.place, arguments.lat, arguments.lon)
            try:
                await HouseholdWeather(sessions, None).set_place(household_id, place)
            except ValueError as error:
                raise SystemExit(str(error)) from error
            print(f"home is {place.name} ({place.latitude}, {place.longitude})")
            return
        if arguments.command == "aliases":
            reminders = HouseholdReminders(sessions)
            try:
                member = await reminders.member_id(household_id, arguments.member)
                if member is None:
                    raise ReminderError("Say which member.")
                saved = await reminders.set_aliases(household_id, member, arguments.names)
            except ReminderError as error:
                raise SystemExit(str(error)) from error
            print(f"{arguments.member} is also: {saved or '(no other names)'}")
            return
        if arguments.command == "text-events":
            reminders = HouseholdReminders(sessions)
            try:
                member = await reminders.member_id(household_id, arguments.member)
                if member is None:
                    raise ReminderError("Say which member.")
                await reminders.set_text_events(household_id, member, on=arguments.on)
            except ReminderError as error:
                raise SystemExit(str(error)) from error
            where = "their own calendar" if arguments.on else "the Family calendar"
            print(f"events texted in for {arguments.member} go on {where}")
            return
        if arguments.command == "chores":
            reminders = HouseholdReminders(sessions)
            try:
                member = await reminders.member_id(household_id, arguments.member)
                if member is None:
                    raise ReminderError("Say which member.")
                await reminders.set_does_chores(household_id, member, on=arguments.on)
            except ReminderError as error:
                raise SystemExit(str(error)) from error
            can = "can" if arguments.on else "can no longer"
            print(f"{arguments.member} {can} have chores and to-dos")
            return
        if arguments.command == "consent":
            reminders = HouseholdReminders(sessions)
            try:
                texted = await reminders.member_id(household_id, arguments.member)
            except ReminderError as error:
                raise SystemExit(str(error)) from error
            if texted is None:
                raise SystemExit("name the member")
            if arguments.revoke:
                await reminders.revoke_consent(household_id, texted)
                print(f"Mom Bot no longer texts {arguments.member}")
                return
            if not arguments.phone or not arguments.source:
                raise SystemExit("--phone and --source are needed to record a yes")
            await reminders.consent(household_id, texted, arguments.phone, source=arguments.source)
            print(f"Mom Bot may text {arguments.member} at {arguments.phone}")
            return
        if arguments.command in {"approve-code", "approve-phones", "approve-revoke"}:
            approvals = HouseholdApprovals(sessions)
            if arguments.command == "approve-phones":
                names = await HouseholdReminders(sessions).names(household_id)
                for phone in await approvals.devices(household_id):
                    state = "revoked" if phone.revoked_at else "live"
                    push = "push" if phone.can_push else "no push"
                    who = names.get(phone.member_id, "?")
                    print(f"{phone.id}  {state:7}  {who}  {phone.label}  {push}")
                return
            if arguments.command == "approve-revoke":
                if not await approvals.revoke(household_id, UUID(arguments.phone)):
                    raise SystemExit("no such phone for this household")
                print("revoked; that phone can no longer approve anything")
                return
            member = await HouseholdReminders(sessions).member_id(household_id, arguments.member)
            if member is None:
                raise SystemExit("Say which member.")
            try:
                issued = await approvals.issue_code(household_id, member, arguments.label)
            except ApprovalError as error:
                raise SystemExit(str(error)) from error
            print(f"phone {issued.id}")
            print(f"code {issued.token}")
            print("Type it in Oma Approve (gudvector.com/approve) within 30 minutes; once.")
            return
        links = HouseholdDisplayLinks(sessions)
        if arguments.command.startswith("connector-"):
            await _connector(HouseholdConnector(sessions), household_id, arguments)
            return
        if arguments.command == "display-link":
            issued = await links.issue(household_id, arguments.label)
            print(f"link {issued.id}")
            print(f"{arguments.site.rstrip('/')}/display#key={issued.token}")
            print("Open that address once on the screen; it isn't shown again.")
            return
        if arguments.command == "display-code":
            issued = await links.issue_code(household_id, arguments.label)
            print(f"link {issued.id}")
            print(f"code {issued.token}")
            print("Type it on the screen's 'not linked' page within 30 minutes; it works once.")
            return
        if arguments.command == "links":
            for link in await links.links(household_id):
                state = "revoked" if link.revoked_at else "live"
                print(f"{link.id}  {state:7}  {link.label}  last seen {link.last_seen_at or '-'}")
            return
        if arguments.command == "revoke":
            if not await links.revoke(household_id, UUID(arguments.link)):
                raise SystemExit("no such link for this household")
            print("revoked; the screen goes blank on its next refresh")
            return
        try:
            print(await household_connect_url(GoogleCalendarSettings(), sessions, household_id))
        except CalendarConnectError as refused:
            raise SystemExit(str(refused)) from refused
    finally:
        await engine.dispose()


async def _connector(
    connector: HouseholdConnector, household_id: UUID, arguments: argparse.Namespace
) -> None:
    if arguments.command == "connector-code":
        link_id, code = await connector.issue_code(household_id, arguments.label)
        print(f"link {link_id}")
        print(f"code {code}")
        print("Type it on the assistant's 'Connect to Oma' page within 30 minutes; it works once.")
    elif arguments.command == "connector-links":
        for link in await connector.links(household_id):
            state = "revoked" if link.revoked_at else "live" if link.connected else "waiting"
            print(f"{link.id}  {state:7}  {link.label}  last seen {link.last_seen_at or '-'}")
    elif arguments.command == "connector-revoke":
        if not await connector.revoke(household_id, UUID(arguments.link)):
            raise SystemExit("no such connector link for this household")
        print("revoked; that assistant's next read is refused")
    else:
        for topic in TOPICS:
            if getattr(arguments, topic) is not None:
                await connector.allow(household_id, topic, arguments.__dict__[topic] == "on")
        checklist = await connector.checklist(household_id)
        print(", ".join(f"{t} {'on' if checklist.allows(t) else 'off'}" for t in TOPICS))


def _e164(value: str) -> str:
    if not re.fullmatch(r"\+[1-9]\d{7,14}", value):
        raise argparse.ArgumentTypeError("use the +1... form")
    return value


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("push-key", help="make a VAPID key for GVAS_HOUSEHOLD_PUSH_*")
    create = commands.add_parser("create")
    create.add_argument("--name", required=True)
    member = commands.add_parser("member")
    member.add_argument("--household", required=True)
    member.add_argument("--name", required=True)
    member.add_argument("--time-zone", default="America/Los_Angeles")
    member.add_argument("--color")
    member.add_argument("--group", action="store_true")
    member.add_argument("--work-blocks", action="store_true")
    member.add_argument("--ring-rank", type=int)
    connect = commands.add_parser("connect-url")
    connect.add_argument("--household", required=True)
    issue = commands.add_parser("display-link")
    issue.add_argument("--household", required=True)
    issue.add_argument("--label", default="Counter")
    issue.add_argument("--site", default="https://gudvector.com")
    code = commands.add_parser("display-code")
    code.add_argument("--household", required=True)
    code.add_argument("--label", default="Counter")
    listing = commands.add_parser("links")
    listing.add_argument("--household", required=True)
    revoke = commands.add_parser("revoke")
    revoke.add_argument("--household", required=True)
    revoke.add_argument("--link", required=True)
    connector_code = commands.add_parser("connector-code", help="connect one assistant")
    connector_code.add_argument("--household", required=True)
    connector_code.add_argument("--label", default="Claude")
    commands.add_parser("connector-links").add_argument("--household", required=True)
    connector_revoke = commands.add_parser("connector-revoke")
    connector_revoke.add_argument("--household", required=True)
    connector_revoke.add_argument("--link", required=True)
    connector_allow = commands.add_parser("connector-allow", help="what assistants may read")
    connector_allow.add_argument("--household", required=True)
    for topic in TOPICS:
        connector_allow.add_argument(f"--{topic}", choices=("on", "off"))
    aliases = commands.add_parser("aliases", help="replace a member's other names")
    aliases.add_argument("--household", required=True)
    aliases.add_argument("--member", required=True)
    aliases.add_argument("names", nargs="*")
    home = commands.add_parser("home", help="where home is, for the weather")
    home.add_argument("--household", required=True)
    home.add_argument("--place", required=True, help='e.g. "Springfield, Illinois"')
    home.add_argument("--lat", type=float, required=True)
    home.add_argument("--lon", type=float, required=True)
    text_events = commands.add_parser(
        "text-events", help="whether texted-in events for a member go on their own calendar"
    )
    text_events.add_argument("--household", required=True)
    text_events.add_argument("--member", required=True)
    on_off = text_events.add_mutually_exclusive_group(required=True)
    on_off.add_argument("--on", dest="on", action="store_true")
    on_off.add_argument("--off", dest="on", action="store_false")
    does_chores = commands.add_parser(
        "chores", help="whether chores and to-dos may go to a member (--off for a pet)"
    )
    does_chores.add_argument("--household", required=True)
    does_chores.add_argument("--member", required=True)
    chores_on = does_chores.add_mutually_exclusive_group(required=True)
    chores_on.add_argument("--on", dest="on", action="store_true")
    chores_on.add_argument("--off", dest="on", action="store_false")
    approve_code = commands.add_parser("approve-code", help="pair a member's phone for approvals")
    approve_code.add_argument("--household", required=True)
    approve_code.add_argument("--member", required=True)
    approve_code.add_argument("--label", default="Phone")
    approve_phones = commands.add_parser("approve-phones")
    approve_phones.add_argument("--household", required=True)
    approve_revoke = commands.add_parser("approve-revoke")
    approve_revoke.add_argument("--household", required=True)
    approve_revoke.add_argument("--phone", required=True)
    house_list = commands.add_parser(
        "house-list", help="keep the household's own house jobs (a JSON file) in its settings"
    )
    house_list.add_argument("--household", required=True)
    house_list.add_argument("--file", required=True)
    house_list.add_argument("--city", required=True)
    house_list.add_argument("--state", required=True)
    oma_words = commands.add_parser(
        "oma-words", help="keep the household's own words for Oma (a JSON file) in its settings"
    )
    oma_words.add_argument("--household", required=True)
    oma_words.add_argument("--file", required=True)
    pilot_invite = commands.add_parser(
        "pilot-invite", help="pilot service only: a new family and its one-time signup link"
    )
    pilot_invite.add_argument("--name", required=True)
    pilot_invite.add_argument("--time-zone", default="America/Los_Angeles")
    commands.add_parser("pilot-families", help="pilot service only: the families")
    pilot_remove = commands.add_parser(
        "pilot-remove",
        help="pilot service only: delete one family and everything it stored, for good",
    )
    pilot_remove.add_argument("--family", required=True)
    pilot_remove.add_argument("--confirm", required=True, help="the family's exact name")
    consent = commands.add_parser("consent")
    consent.add_argument("--household", required=True)
    consent.add_argument("--member", required=True)
    consent.add_argument("--phone", type=_e164)
    consent.add_argument("--source", help="how the yes was given")
    consent.add_argument("--revoke", action="store_true")
    asyncio.run(_run(parser.parse_args(argv)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
