"""What each account may do: named permissions, profiles (sets of permissions) and the exceptions of single users.

A user's role is the key of a profile. Administrators always have everything, and only they reach accounts and
profiles, so no one can lock them out or give themselves more. The other built-in profiles can be changed; what is
stored then replaces the defaults below. users.access holds a user's exceptions, {permission: true or false}.
Anything unknown or unreadable counts as not allowed."""
import json, secrets
from . import db

# group -> (key, label, hint, permission it needs)
GROUPS = (
    ('Site', (
        ('dashboard', 'Dashboard', 'Without it, the first page is Everything', None),
        ('authors', 'Authors', 'The list page', None),
        ('themes', 'Themes', 'The list page', None),
        ('tags', 'Tags', 'The list page', None),
        ('series', 'Series & collections', 'The list page', None),
        ('folders', 'Folders', '', 'filenames'),
        ('reading', 'Reading', 'The reading list, status and remembered position', None),
        ('filenames', 'File names and paths', 'Shown on records and in the reader', None),
        ('download', 'Download files', 'Files that open in the site can still be read', None),
        ('export', 'Export the catalog', 'CSV of all records or a search', None))),
    ('Records', (
        ('private', 'Hidden records and notes', 'Also cite keys, dates added, history and the Personal folder', None),
        ('edit', 'Edit records', 'All fields, file roles and the cover', None),
        ('files', 'Manage files of a record', 'Rename, attach, detach, move to the BIN', 'edit'),
        ('delete', 'Delete records', 'In the edit view, the review queue and in bulk', None),
        ('share', 'Make share links', 'Public downloads of single files', 'download'))),
    ('Settings: catalog', (
        ('s_upload', 'Add files', 'They wait under Imports for approval', None),
        ('s_folder', 'Process the import folder', '', None),
        ('s_create', 'Create empty records', '', 'edit'),
        ('s_imports', 'Imports', 'Edit, approve and reject', None),
        ('s_review', 'Review queue', 'Correct the main fields and mark as reviewed', None),
        ('s_unlinked', 'Unlinked files', 'Make records, attach, move to the BIN', None),
        ('s_missing', 'Missing files', '', None),
        ('s_filetypes', 'File types', '', None),
        ('s_export', 'Export', 'Includes the list of files', None),
        ('s_shares', 'Share links', 'See and revoke the links of all users', None),
        ('s_maintenance', 'Maintenance', 'Scan, covers, themes, search index', 'private'),
        ('s_bin', 'BIN', 'See and empty it; emptying cannot be undone', 'private'))),
    ('Settings: classification', (
        ('s_authors', 'Author names', 'Merge and rename', None),
        ('s_themes', 'Themes', 'Create, edit and delete', None),
        ('s_tags', 'Tags', 'Create, rename, merge and delete', None))),
    ('Settings: system', (
        ('s_signins', 'Failed sign-ins', 'Shows user names and addresses', None),
        ('s_diagnostics', 'Diagnostics', '', 'private'),
        ('s_log', 'Errors and messages', '', 'private'),
        ('s_activity', 'Activity', 'The history and graphs of all users; without it, the overview shows only the person’s own', 'private'),
        ('s_options', 'Options', 'Site title, citations and the weekly reminder', None))),
)
NEEDS = {k: needs for _, items in GROUPS for k, _, _, needs in items}
LABELS = {k: label for _, items in GROUPS for k, label, _, _ in items}
ALL = frozenset(NEEDS)
SETTINGS = frozenset(k for k in ALL if k.startswith('s_'))

_READER = {'dashboard', 'authors', 'themes', 'tags', 'series', 'folders', 'reading', 'filenames', 'download', 'export'}
BUILTIN = {
    'reader': ('Reader', frozenset(_READER)),
    'contributor': ('Contributor', frozenset(_READER | {'delete', 's_upload', 's_imports', 's_review', 's_unlinked', 's_missing', 's_filetypes',
                                                        's_export', 's_authors', 's_themes', 's_tags'})),
    'yearly': ('Yearly subscription', frozenset({'authors', 'themes', 'tags', 'download'})),
    'admin': ('Administrator', ALL),
}
# one login used by many people: never more than these. It does not open files in the site either, only downloads
# them, a fixed number a day (auth.DAILY_DOWNLOADS)
YEARLY_MAX = frozenset(_READER - {'reading'})


def most(key):
    """The permissions a profile can have at all."""
    return YEARLY_MAX if key == 'yearly' else ALL


def close(perms):
    """Without the permissions whose requirement is missing."""
    perms = set(perms) & ALL
    while True:
        bad = {k for k in perms if NEEDS[k] and NEEDS[k] not in perms}
        if not bad:
            return frozenset(perms)
        perms -= bad


def _profile(key, row):
    builtin = BUILTIN.get(key)
    perms = builtin[1] if builtin else frozenset()
    if row and key != 'admin':
        try:
            perms = close(x for x in json.loads(row['perms']) if x in most(key))
        except (ValueError, TypeError):
            perms = frozenset()
    return dict(key=key, name=builtin[0] if builtin else row['name'], perms=perms, builtin=bool(builtin),
                changed=bool(builtin and perms != builtin[1]))


def profiles():
    """Every profile: the built-in ones, then those made here by name."""
    rows = {r['key']: r for r in db.get().execute('SELECT * FROM profiles')}
    own = sorted((_profile(k, r) for k, r in rows.items() if k not in BUILTIN), key=lambda p: p['name'].lower())
    return [_profile(k, rows.get(k)) for k in BUILTIN] + own


def profile(key):
    row = db.get().execute('SELECT * FROM profiles WHERE key=?', (key,)).fetchone()
    return _profile(key, row) if row or key in BUILTIN else None


def assignable():
    """The profiles an account can be given; the yearly one belongs to the yearly login."""
    return [p for p in profiles() if p['key'] != 'yearly']


def _key(user):
    return 'yearly' if user['kind'] == 'yearly' else user['role']


def profile_of(user):
    return profile(_key(user)) or dict(key=user['role'], name='(deleted profile)', perms=frozenset(), builtin=False, changed=False)


def exceptions(user):
    """{permission: bool} where the user differs from the profile."""
    if _key(user) in ('admin', 'yearly'):
        return {}
    try:
        d = json.loads(user['access'] or '{}')
        return {k: v for k, v in d.items() if k in ALL and isinstance(v, bool)}
    except (ValueError, AttributeError):
        # unreadable: take everything away rather than fall back to more than was meant
        return {k: False for k in ALL}


def of_user(user):
    """The permissions in force for a user row."""
    base = profile_of(user)['perms']
    ex = exceptions(user)
    return close((base | {k for k, v in ex.items() if v}) - {k for k, v in ex.items() if not v}) if ex else base


def set_exceptions(user, wanted):
    """Store how `wanted` differs from the user's profile. Returns the permissions now in force."""
    base, wanted = profile_of(user)['perms'], close(wanted)
    diff = {k: k in wanted for k in sorted(ALL) if (k in wanted) != (k in base)}
    with db.tx() as c:
        c.execute('UPDATE users SET access=? WHERE id=?', (json.dumps(diff) if diff else None, user['id']))
    return wanted


def save_profile(key, name, perms):
    """Create (key None) or change a profile. Returns its key."""
    if key == 'admin':
        raise ValueError('administrators always have every permission')
    if key and not profile(key):
        raise ValueError('no such profile')
    if key in BUILTIN:
        name = BUILTIN[key][0]
    name = ' '.join((name or '').split())
    if not name or len(name) > 40:
        raise ValueError('give the profile a name of up to 40 characters')
    if any(p['name'].lower() == name.lower() and p['key'] != key for p in profiles()):
        raise ValueError(f'there is already a profile called {name}')
    key = key or 'p' + secrets.token_hex(4)
    perms = close(x for x in perms if x in most(key))
    with db.tx() as c:
        if key in BUILTIN and perms == BUILTIN[key][1]:
            c.execute('DELETE FROM profiles WHERE key=?', (key,))
        else:
            c.execute('INSERT INTO profiles(key,name,perms) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET name=excluded.name, perms=excluded.perms',
                      (key, name, json.dumps(sorted(perms))))
    return key


def delete_profile(key):
    """Delete a profile made here; a built-in one goes back to its defaults."""
    if key not in BUILTIN and db.get().execute('SELECT 1 FROM users WHERE role=?', (key,)).fetchone():
        raise ValueError('accounts still use this profile: give them another one first')
    with db.tx() as c:
        c.execute('DELETE FROM profiles WHERE key=?', (key,))
