# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

### NOTE: the voting handlers require login for ASF committers only.
### Obviously, this is not a general purpose solution. Something for
### the future, to figure out how we'd like to do configuration
### authorization for various install scenarios and authn systems.

import pathlib
import datetime
import functools
import json
import logging
import random
import re
import secrets
from contextlib import closing
from urllib.parse import quote

from easydict import EasyDict as edict
import asfpy.stopwatch
import quart
import asfquart.session
from asfquart.auth import Requirements as R
import ezt

import steve.election
import steve.crypto
import steve.persondb
import steve.vtypes.stv

APP = asfquart.APP
_LOGGER = logging.getLogger(__name__)

THIS_DIR = pathlib.Path(__file__).resolve().parent
DB_FNAME = THIS_DIR / APP.cfg.db
TEMPLATES = THIS_DIR / 'templates'
STATICDIR = THIS_DIR / 'static'
DOCSDIR = THIS_DIR / 'docs'

# Formatted values to inject into templates.
FMT_DATE = '%b %d'
FMT_DATE_FULL = '%Y-%m-%d %H:%M UTC'
SOON_1HOUR = 60 * 60
SOON_CUTOFF = 48 * SOON_1HOUR  # 48 hours, in seconds

T_BAD_EID = APP.load_template(TEMPLATES / 'e_bad_eid.ezt')
T_BAD_IID = APP.load_template(TEMPLATES / 'e_bad_iid.ezt')
T_BAD_PID = APP.load_template(TEMPLATES / 'e_bad_pid.ezt')
T_MANAGE_VOTERS = APP.load_template(TEMPLATES / 'manage-voters.ezt')
T_MANAGE_VOTER = APP.load_template(TEMPLATES / 'manage-voter.ezt')


def rewrite_description(issue):
    """Split the description into plain text and document links for EZT."""
    desc = issue.description or ''
    parts = []
    start = 0
    for match in re.finditer(r'doc:([A-Za-z0-9][A-Za-z0-9._-]*)', desc):
        if start < match.start():
            parts.append(edict(text=desc[start : match.start()], doc_href=None))
        filename = match.group(1)
        href = f'/docs/{issue.iid}/{quote(filename, safe="")}'
        parts.append(edict(text=filename, doc_href=href))
        start = match.end()
    if start < len(desc):
        parts.append(edict(text=desc[start:], doc_href=None))
    issue.description_parts = parts


async def basic_info():
    """Return base-level EZT template data."""

    basic = edict()

    # Flashes are stored in the Session. Fetch and turn each flash into
    # EasyDict objects for use by templates.
    # NOTE: .flash() is called with (message, category), but the
    #   .get_flashed_messages() returns tuples of (category, message)
    basic.flashes = [
        edict(message=f[1], category=f[0])
        for f in quart.get_flashed_messages(with_categories=True)
    ]

    s = await asfquart.session.read()
    if s:
        basic.update(
            uid=s['uid'],
            name=s['fullname'],
            email=s['email'],
        )
    else:
        # No session.
        basic.update(
            uid=None,
            name=None,
            email=None,
        )

    basic.csrf_token = quart.session.setdefault('csrf_token', secrets.token_urlsafe(32))

    return basic


@APP.before_request
async def check_csrf():
    """Require the session's token on application mutations, including JSON requests."""
    if quart.request.method != 'POST' or not quart.request.path.startswith('/do-'):
        return
    expected = quart.session.get('csrf_token')
    supplied = quart.request.headers.get('X-CSRFToken')
    if supplied is None:
        supplied = (await quart.request.form).get('csrf_token')
    if (
        not isinstance(expected, str)
        or not isinstance(supplied, str)
        or not secrets.compare_digest(expected.encode(), supplied.encode())
    ):
        quart.abort(400, 'Invalid CSRF token')


def require_election_owner(func):
    """Limit management to the owner until delegated authz has a defined contract."""

    @functools.wraps(func)
    async def checked(election, *args, **kwargs):
        session = await asfquart.session.read()
        if not session or session['uid'] != election.get_metadata().owner_pid:
            quart.abort(403)
        return await func(election, *args, **kwargs)

    return checked


async def _set_election_date(election, field):
    """Helper to set open_at or close_at on an election, with validation and logging."""
    result = await basic_info()
    data = await quart.request.get_json()
    if not isinstance(data, dict) or not isinstance(data.get('date'), str):
        quart.abort(400, 'Missing date')
    date_str = data['date']

    # Validate date (basic check)
    try:
        date = datetime.date.fromisoformat(date_str)
    except ValueError:
        quart.abort(400, 'Invalid date format')
    timestamp = int(
        datetime.datetime.combine(
            date, datetime.time(), datetime.timezone.utc
        ).timestamp()
    )

    # Set the date on the election (field is 'open_at' or 'close_at')
    with election.transaction():
        state = election.get_state()
        if state == election.S_CLOSED or (
            field == 'open_at' and state != election.S_EDITABLE
        ):
            quart.abort(409, 'This election date can no longer be edited')
        if field == 'open_at':
            election.set_open_at(timestamp)
        elif field == 'close_at':
            election.set_close_at(timestamp)
        else:
            quart.abort(400, 'Invalid field')

    _LOGGER.info(
        f'User[U:{result.uid}] set {field} for election[E:{election.eid}] to {date_str}'
    )
    return '', 204


# Define a bunch of helpers for recording "flash" messages in the session.
# Each helper function is:
#    async def flash_FOO(message)
# where FOO is one of the eight Bootstrap alert classes. See:
#    https://getbootstrap.com/docs/5.0/components/alerts/#examples
flash_primary = functools.partial(quart.flash, category='primary')
flash_secondary = functools.partial(quart.flash, category='secondary')
flash_success = functools.partial(quart.flash, category='success')
flash_danger = functools.partial(quart.flash, category='danger')
flash_warning = functools.partial(quart.flash, category='warning')
flash_info = functools.partial(quart.flash, category='info')
flash_light = functools.partial(quart.flash, category='light')
flash_dark = functools.partial(quart.flash, category='dark')


@APP.get('/')
@APP.use_template(TEMPLATES / 'home.ezt')
async def home_page():
    result = await basic_info()
    result.title = 'Home'

    return result


@APP.get('/voter')
@asfquart.auth.require({R.committer})  ### need general solution
@APP.use_template(TEMPLATES / 'voter.ezt')
async def voter_page():
    result = await basic_info()
    result.title = 'Voting'

    with asfpy.stopwatch.Stopwatch():
        # These are lists of EasyDict instances for each Election.
        election = steve.election.Election.open_to_pid(DB_FNAME, result.uid)
        owned = steve.election.Election.owned_elections(DB_FNAME, result.uid)

    result.open_elections = [postprocess_election(e) for e in election]
    result.upcoming_elections = [
        postprocess_election(e)
        for e in steve.election.Election.upcoming_to_pid(DB_FNAME, result.uid)
    ]
    result.past_elections = []  ### TBD

    result.len_open = len(result.open_elections)
    result.len_upcoming = len(result.upcoming_elections)
    result.len_past = len(result.past_elections)

    ### no longer needed? move to navbar?
    result.len_owned = len(owned)

    if result.len_open:
        result.active_tab = 'open'
    elif result.len_upcoming:
        result.active_tab = 'upcoming'
    else:
        result.active_tab = 'past'

    return result


def load_election(func):
    """Decorator to load/pass-argument an Election from EID."""

    @functools.wraps(func)
    async def loader(eid, *args, **kwargs):
        try:
            with steve.election.Election(DB_FNAME, eid) as election:
                return await func(election, *args, **kwargs)
        except steve.election.ElectionNotFound:
            result = await basic_info()
            result.title = 'Unknown Election'
            result.eid = eid
            # Note: result.uid (and friends) are needed for the navbar.
            raise_404(T_BAD_EID, result)
            # NOTREACHED

        except steve.election.ElectionBadState:
            quart.abort(409, 'The election is not in the required state')

        except steve.election.VoterNotFound:
            quart.abort(404, 'This person is not on the election voter list')

    return loader


def load_election_issue(func):
    """Decorator to load/pass-argument an Election from EID."""

    @load_election
    @functools.wraps(func)
    async def loader(e, iid):
        try:
            i = e.get_issue(iid)

            ### get_issue() should return an edict. fix it here.
            issue = edict(iid=iid, title=i[0], description=i[1], vtype=i[2], kv=i[3])
            return await func(e, issue)
        except steve.election.IssueNotFound:
            result = await basic_info()
            result.title = 'Unknown Issue'
            result.eid = e.eid
            result.iid = iid
            # Note: result.uid (and friends) are needed for the navbar.
            raise_404(T_BAD_IID, result)
            # NOTREACHED

    return loader


@APP.get('/vote-on/<eid>')
@asfquart.auth.require({R.committer})  ### need general solution
@load_election
@APP.use_template(TEMPLATES / 'vote-on.ezt')
async def vote_on_page(election):
    result = await basic_info()
    result.title = 'Vote On Election'
    result.eid = election.eid

    result.election = election.get_metadata()
    result.e_title = result.election.title

    # Fetch owner name from PersonDB
    with steve.persondb.PersonDB.open(DB_FNAME) as pdb:
        try:
            owner_person = pdb.get_person(result.election.owner_pid)
            result.election.owner_name = owner_person[0]
        except steve.persondb.PersonNotFound:
            result.election.owner_name = 'unknown'

    # Check if user can vote in this election (has mayvote entries)
    election.q_find_issues.perform(result.uid, election.eid)
    eligible = {row.iid for row in election.q_find_issues.fetchall()}
    if not eligible:
        result = await basic_info()
        result.title = 'Access Denied'
        result.eid = election.eid
        raise_404(T_BAD_EID, result)  # Reuse template for consistency

    # Add more stuff into the Election instance.
    _ = postprocess_election(result.election)

    all_issues = [issue for issue in election.list_issues() if issue.iid in eligible]

    # Split into YNA and STV issues, sort each by title
    issues_yna = [i for i in all_issues if i.vtype == 'yna']
    issues_yna.sort(key=lambda i: i.title)
    issues_stv = [i for i in all_issues if i.vtype == 'stv']
    issues_stv.sort(key=lambda i: i.title)

    # Add seats and normalized candidates to STV issues from KV
    for issue in issues_stv:
        issue.seats = issue.kv.get('seats', 0)
        candidates = steve.vtypes.stv.get_candidates(issue.kv)
        issue.candidates = [
            {'label': label, **candidate} for label, candidate in candidates.items()
        ]
        # Shuffle candidates to prevent bias towards the first listed candidate
        random.shuffle(issue.candidates)

    result.stv_candidates_json = json.dumps(
        {
            issue.iid: {
                'seats': issue.seats,
                'title': issue.title,
                'candidates': issue.candidates,
            }
            for issue in issues_stv
        }
    )

    # Compute counts and plurals
    yna_count = len(issues_yna)
    stv_count = len(issues_stv)
    result.has_yna_issues = ezt.boolean(yna_count > 0)
    result.has_stv_issues = ezt.boolean(stv_count > 0)
    result.are_yna_plural = ezt.boolean(yna_count > 1)
    result.are_stv_plural = ezt.boolean(stv_count > 1)

    # Combine: STV first, then YNA
    result.issues = issues_stv + issues_yna
    result.issue_count = len(result.issues)

    for issue in result.issues:
        rewrite_description(issue)

    result.has_voted = None  # Leave as None for now

    return result


@APP.get('/admin')
@asfquart.auth.require({R.committer})  ### need general solution
@APP.use_template(TEMPLATES / 'admin.ezt')
async def admin_page():
    result = await basic_info()
    result.title = 'Administration'

    with asfpy.stopwatch.Stopwatch():
        # These are lists of EasyDict instances for each Election.
        election = steve.election.Election.open_to_pid(DB_FNAME, result.uid)
        owned = steve.election.Election.owned_elections(DB_FNAME, result.uid)

    result.owned = [postprocess_election(e) for e in owned]

    with steve.persondb.PersonDB.open(DB_FNAME) as pdb:
        try:
            name, _ = pdb.get_person(result.uid)
        except steve.persondb.PersonNotFound:
            result.title = 'Unknown Person'
            result.pid = result.uid
            raise_404(T_BAD_PID, result)
    for owned_election in result.owned:
        owned_election.owner_name = name

    result.len_election = len(election)
    result.len_owned = len(owned)

    return result


@APP.get('/manage/<eid>')
@asfquart.auth.require({R.committer})  ### need general solution
@load_election
@require_election_owner
@APP.use_template(TEMPLATES / 'manage.ezt')
async def manage_page(election):
    result = await basic_info()
    result.title = 'Manage an Election'
    result.eid = election.eid

    result.election = election.get_metadata()
    result.e_title = result.election.title
    result.e_state = result.election.state

    # Add more stuff into the Election instance.
    _ = postprocess_election(result.election)

    result.issues = election.list_issues()
    result.issue_count = len(result.issues)

    return result


async def voter_management_data(election, *, pids='', selected=None, error=None):
    result = await basic_info()
    result.title = 'Manage Voters'
    result.eid = election.eid
    result.election = election.get_metadata()
    result.issues = election.list_issues()
    result.voters = election.list_voters()
    for voter in result.voters:
        voter.name = voter.name or voter.pid
        voter.url_pid = quote(voter.pid, safe='')
    result.voter_count = len(result.voters)
    result.pids = pids
    result.error = error
    for issue in result.issues:
        issue.selected = ezt.boolean(selected is None or issue.iid in selected)
    return result


@APP.get('/manage-voters/<eid>')
@asfquart.auth.require({R.committer})
@load_election
@require_election_owner
@APP.use_template(TEMPLATES / 'manage-voters.ezt')
async def manage_voters_page(election):
    return await voter_management_data(election)


@APP.post('/do-add-voters/<eid>')
@asfquart.auth.require({R.committer})
@load_election
@require_election_owner
async def do_add_voters_endpoint(election):
    form = await quart.request.form
    raw_pids = form.get('pids', '')
    pids = list(dict.fromkeys(raw_pids.replace(',', ' ').split()))
    iids = form.getlist('issue')
    try:
        election.add_voters(pids, iids)
    except (
        ValueError,
        steve.persondb.PersonNotFound,
        steve.election.IssueNotFound,
    ) as ex:
        if isinstance(ex, steve.persondb.PersonNotFound):
            error = f'ASF ID "{ex.pid}" is not in the voter directory. No voters were added.'
        elif isinstance(ex, steve.election.IssueNotFound):
            error = (
                'An issue is no longer available. Review your selection and try again.'
            )
        else:
            error = str(ex)
        data = await voter_management_data(
            election, pids=raw_pids, selected=iids, error=error
        )
        return quart.Response(
            asfquart.utils.render(T_MANAGE_VOTERS, data),
            status=400,
            mimetype='text/html',
        )
    await flash_success(f'Updated voter eligibility for {len(pids)} ASF IDs.')
    return quart.redirect(f'/manage-voters/{election.eid}', code=303)


async def voter_editor_data(election, pid, *, selected=None, error=None):
    eligible = election.get_voter_issues(pid)
    result = await basic_info()
    result.title = 'Edit Voter Eligibility'
    result.eid = election.eid
    result.election = election.get_metadata()
    result.pid = pid
    result.url_pid = quote(pid, safe='')
    result.error = error
    result.issues = election.list_issues()
    for issue in result.issues:
        issue.selected = ezt.boolean(
            issue.iid in (eligible if selected is None else selected)
        )
    return result


@APP.get('/manage-voter/<eid>/<pid>')
@asfquart.auth.require({R.committer})
@load_election
@require_election_owner
@APP.use_template(TEMPLATES / 'manage-voter.ezt')
async def manage_voter_page(election, pid):
    return await voter_editor_data(election, pid)


@APP.post('/do-set-voter/<eid>/<pid>')
@asfquart.auth.require({R.committer})
@load_election
@require_election_owner
async def do_set_voter_endpoint(election, pid):
    if not election.is_editable():
        quart.abort(409, 'The voter list is frozen')
    form = await quart.request.form
    iids = form.getlist('issue')
    if not iids:
        error = (
            'Select at least one issue, or use Remove voter to remove all eligibility.'
        )
    else:
        try:
            election.set_voter_issues(pid, iids)
        except steve.election.IssueNotFound:
            error = (
                'An issue is no longer available. Review your selection and try again.'
            )
        else:
            await flash_success(f'Updated eligibility for {pid}.')
            return quart.redirect(f'/manage-voters/{election.eid}', code=303)
    data = await voter_editor_data(election, pid, selected=iids, error=error)
    return quart.Response(
        asfquart.utils.render(T_MANAGE_VOTER, data), status=400, mimetype='text/html'
    )


@APP.post('/do-remove-voter/<eid>/<pid>')
@asfquart.auth.require({R.committer})
@load_election
@require_election_owner
async def do_remove_voter_endpoint(election, pid):
    election.set_voter_issues(pid, [])
    await flash_success(f'Removed {pid} from this election.')
    return quart.redirect(f'/manage-voters/{election.eid}', code=303)


@APP.get('/manage-stv/<eid>/<iid>')
@asfquart.auth.require({R.committer})  ### need general solution
@load_election_issue
@require_election_owner
@APP.use_template(TEMPLATES / 'manage-stv.ezt')
async def manage_stv_page(election, issue):
    if issue.vtype != 'stv':
        # This page is just for STV issues. Redirect to the Election
        # management page.
        return quart.redirect(f'/manage/{election.eid}', code=303)

    result = await basic_info()
    result.title = 'Manage an STV Issue'
    result.eid = election.eid
    result.issue = issue

    result.election = election.get_metadata()
    result.e_title = result.election.title
    result.e_state = result.election.state

    # Add more stuff into the Election instance.
    _ = postprocess_election(result.election)

    kv = edict(issue.kv)
    result.seats = kv.seats

    ### list of candidates. see KV.LABELMAP
    # result.count = len(result.candidates)

    return result


@APP.post('/do-set-open_at/<eid>')
@asfquart.auth.require({R.committer})
@load_election
@require_election_owner
async def do_set_open_at_endpoint(election):
    return await _set_election_date(election, 'open_at')


@APP.post('/do-set-close_at/<eid>')
@asfquart.auth.require({R.committer})
@load_election
@require_election_owner
async def do_set_close_at_endpoint(election):
    return await _set_election_date(election, 'close_at')


@APP.post('/do-vote/<eid>')
@asfquart.auth.require({R.committer})
@load_election
async def do_vote_endpoint(election):
    result = await basic_info()

    form = await quart.request.form
    votes = {}
    for key, value in form.items():
        if key.startswith('vote-'):
            if len(form.getlist(key)) != 1:
                quart.abort(400, 'Multiple votes submitted for one issue')
            iid = key.split('-', 1)[1]
            votes[iid] = value
    if not votes:
        quart.abort(400, 'No vote data provided')
    try:
        election.add_votes(result.uid, votes)
    except (ValueError, steve.election.IssueNotFound):
        quart.abort(400, 'Invalid ballot')
    except PermissionError:
        quart.abort(403)

    _LOGGER.info(
        f'User[U:{result.uid}] submitted a ballot in election[E:{election.eid}]'
    )

    await flash_success('Votes submitted successfully!')
    return quart.redirect('/voter', code=303)


@APP.post('/do-create-election')
@asfquart.auth.require({R.pmc_member})  ### need general solution
async def do_create_endpoint():
    "Create a new Election."

    result = await basic_info()

    form = await quart.request.form
    title = form.get('title', '').strip()
    if not title:
        quart.abort(400, 'Election title is required')
    with steve.persondb.PersonDB.open(DB_FNAME) as pdb:
        try:
            pdb.get_person(result.uid)
        except steve.persondb.PersonNotFound:
            quart.abort(
                409, 'Your account has not been loaded into the voter directory'
            )
    with steve.election.Election.create(DB_FNAME, title, result.uid) as election:
        _LOGGER.info(f'User[U:{result.uid}] created election[E:{election.eid}]')
        await flash_success(f'Created election: {title}')
        return quart.redirect(f'/manage/{election.eid}', code=303)


@APP.post('/do-open/<eid>')
@asfquart.auth.require({R.committer})  ### need general solution
@load_election
@require_election_owner
async def do_open_endpoint(election):
    result = await basic_info()

    with steve.persondb.PersonDB.open(DB_FNAME) as pdb:
        election.open(pdb)

    _LOGGER.info(f'User[U:{result.uid}] opened election[E:{election.eid}]')

    title = election.get_metadata().title
    await flash_success(f'Opened election: {title}')

    # Return to the management page for this Election.
    return quart.redirect(f'/manage/{election.eid}', code=303)


@APP.post('/do-close/<eid>')
@asfquart.auth.require({R.committer})  ### need general solution
@load_election
@require_election_owner
async def do_close_endpoint(election):
    result = await basic_info()

    # Close the Election.
    election.close()

    _LOGGER.info(f'User[U:{result.uid}] closed election[E:{election.eid}]')

    title = election.get_metadata().title
    await flash_success(f'Closed election: {title}')

    # Return to the management page for this Election.
    return quart.redirect(f'/manage/{election.eid}', code=303)


@APP.post('/do-add-issue/<eid>')
@asfquart.auth.require({R.committer})  ### need general solution
@load_election
@require_election_owner
async def do_add_issue_endpoint(election):
    result = await basic_info()

    form = await quart.request.form
    title = form.get('title', '').strip()
    if not title:
        quart.abort(400, 'Issue title is required')
    iid = election.add_issue(title, form.get('description', ''), 'yna', None)

    _LOGGER.info(
        f'User[U:{result.uid}] added issue[I:{iid}] to election[E:{election.eid}]'
    )

    await flash_success(f'Issue "{title}" has been added.')

    # Return to the management page for this Election.
    return quart.redirect(f'/manage/{election.eid}', code=303)


@APP.post('/do-edit-issue/<eid>/<iid>')
@asfquart.auth.require({R.committer})  ### need general solution
@load_election_issue
@require_election_owner
async def do_edit_issue_endpoint(election, issue):
    result = await basic_info()

    form = await quart.request.form
    title = form.get('title', '').strip()
    if not title:
        quart.abort(400, 'Issue title is required')

    # Update the title/description.
    ### for now, no way to update the vtype or KV pairs.
    election.edit_issue(
        issue.iid, title, form.get('description', ''), issue.vtype, issue.kv
    )

    _LOGGER.info(
        f'User[U:{result.uid}] edited issue[I:{issue.iid}]'
        f' in election[E:{election.eid}]'
    )

    # Use the new TITLE for this.
    await flash_success(f'Issue "{title}" has been updated.')

    # Return to the management page for this Election.
    return quart.redirect(f'/manage/{election.eid}', code=303)


@APP.post('/do-delete-issue/<eid>/<iid>')
@asfquart.auth.require({R.committer})  ### need general solution
@load_election_issue
@require_election_owner
async def do_delete_issue_endpoint(election, issue):
    result = await basic_info()

    # Issue exists, and was loaded. No errors to handle?
    election.delete_issue(issue.iid)

    _LOGGER.info(
        f'User[U:{result.uid}] deleted issue[I:{issue.iid}]'
        f' from election[E:{election.eid}]'
    )

    await flash_success(f'Issue "{issue.title}" has been deleted.')

    # Return to the management page for this Election.
    return quart.redirect(f'/manage/{election.eid}', code=303)


@APP.get('/profile')
@asfquart.auth.require  # Bare decorator means just require a valid session
@APP.use_template(TEMPLATES / 'profile.ezt')
async def profile_page():
    result = await basic_info()
    result.title = 'Profile'

    return result


@APP.get('/settings')
@asfquart.auth.require  # Bare decorator means just require a valid session
@APP.use_template(TEMPLATES / 'settings.ezt')
async def settings_page():
    result = await basic_info()
    result.title = 'Settings'

    return result


@APP.get('/about')
@APP.use_template(TEMPLATES / 'about.ezt')
async def about_page():
    result = await basic_info()
    result.title = 'About'

    return result


# Serve supporting documents for an issue
@APP.get('/docs/<iid>/<docname>')
@asfquart.auth.require  # fine-grained per-doc authz within the handler
async def serve_doc(iid, docname):
    result = await basic_info()  # get PID  ### grr: called uid

    db = steve.election.Election.open_database(DB_FNAME)
    with closing(db.conn):
        row = db.q_get_mayvote.first_row(result.uid, iid)
    if not row:
        # Nothing fancy. Just pretend the file does not exist
        quart.abort(404)
        # NOTREACHED

    ### verify the propriety of DOCNAME.

    # Return per-issue document.
    return await quart.send_from_directory(DOCSDIR / iid, docname)


# Route to serve static files (CSS and JS)
@APP.get('/static/<path:filename>')
async def serve_static(filename):
    return await quart.send_from_directory(STATICDIR, filename)


@APP.get('/favicon.ico')
async def serve_favicon():
    return await quart.send_from_directory(STATICDIR, 'favicon.ico')


def format_datetime(dt):
    "Format a datetime as absolute or relative."

    # Carry through an absent datetime.
    if dt is None:
        return None

    delta = dt.timestamp() - datetime.datetime.now().timestamp()
    if 0 < delta < SOON_CUTOFF:
        if delta < SOON_1HOUR:
            return f'in about {int(delta / 60)} minutes'
        return f'in about {int(delta / 60 / 60)} hours'

    return f'on {dt.strftime(FMT_DATE)}'  # short format


def postprocess_election(e):
    "Post-process attributes in an Election, as an EasyDict."
    # NOTE: side effects. This function manipulates the E argument.

    # Anything but 1 means the Election is not closed.
    e.closed = ezt.boolean(e.closed == 1)

    # We sometimes get IS_OPENED or STATE. Other times, neither.
    # If no open/closed/state information, then we must be EDITABLE.
    if 'is_opened' in e:
        # Anything but 1 means the Election has not been opened.
        e.is_opened = ezt.boolean(e.is_opened == 1)
    elif 'state' not in e:
        e.is_opened = None  # ezt False
    else:
        e.is_opened = ezt.boolean(e.state != steve.election.Election.S_EDITABLE)
    ### note that IS_OPENED is a misnomer since it is True for closed
    ### elections. We should rename it to LOCKED.

    # note: an election has a third Edit state: not open, not closed;
    # this is called "editable" (S_EDITABLE)

    # Format dates, if present.
    dt_open = (
        datetime.datetime.fromtimestamp(e.open_at, datetime.timezone.utc)
        if e.open_at is not None
        else None
    )
    e.fmt_open_at = format_datetime(dt_open)
    e.fmt_open_at_full = dt_open and dt_open.strftime(FMT_DATE_FULL)
    dt_close = (
        datetime.datetime.fromtimestamp(e.close_at, datetime.timezone.utc)
        if e.close_at is not None
        else None
    )
    e.fmt_close_at = format_datetime(dt_close)
    e.fmt_close_at_full = dt_close and dt_close.strftime(FMT_DATE_FULL)

    # Add ISO date strings for input fields (YYYY-MM-DD)
    e.fmt_open_at_iso = dt_open.date().isoformat() if dt_open else None
    e.fmt_close_at_iso = dt_close.date().isoformat() if dt_close else None

    ### need to figure this out later.
    e.has_voted = None  # EZT False

    return e


def raise_404(template, data):
    content = asfquart.utils.render(template, data)
    quart.abort(quart.Response(content, status=404, mimetype='text/html'))
