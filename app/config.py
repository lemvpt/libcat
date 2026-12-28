"""Settings from environment variables (see .env.example)."""
import os
from pathlib import Path

LIBRARY_ROOT = Path(os.environ.get('LIBRARY_ROOT', '/library')).resolve()
DATA_DIR = Path(os.environ.get('DATA_DIR', '/data')).resolve()
DB_PATH = DATA_DIR / 'library.sqlite'
COVERS_DIR = DATA_DIR / 'covers'
OWN_COVERS_DIR = DATA_DIR / 'own-covers'                # cover images uploaded for a record (not a cache)
CSV_DIR = DATA_DIR / 'csv'
BIN_NAME = os.environ.get('BIN_NAME', '_BIN')          # folder inside the library for removed files
IMPORT_NAME = os.environ.get('IMPORT_NAME', '_IMPORT')  # folder inside the library for files waiting to be imported
STAGING_DIR = DATA_DIR / 'incoming'                    # uploads waiting for approval (outside the synced library)
TMP_DIR = DATA_DIR / 'tmp'                             # scratch space on disk (the container's /tmp is in memory)
UPLOAD_MAX_MB = int(os.environ.get('UPLOAD_MAX_MB', '2048'))
SITE_TITLE = os.environ.get('SITE_TITLE', 'LIBCAT')
COOKIE_SECURE = os.environ.get('COOKIE_SECURE', '1') != '0'   # set 0 only for plain-http local testing
SESSION_DAYS = int(os.environ.get('SESSION_DAYS', '30'))
LOGIN_MAX_FAILS = int(os.environ.get('LOGIN_MAX_FAILS', '5'))      # per username+IP in the window
LOGIN_WINDOW_MIN = int(os.environ.get('LOGIN_WINDOW_MIN', '15'))
# Weekly reminder email (Settings > Options). The mail server is set here only; nothing is sent without SMTP_HOST.
SMTP_HOST = os.environ.get('SMTP_HOST', '').strip()
SMTP_PORT = int(os.environ.get('SMTP_PORT') or '587')
SMTP_SECURITY = (os.environ.get('SMTP_SECURITY') or 'starttls').strip().lower()     # starttls, ssl or none
SMTP_USER = os.environ.get('SMTP_USER', '').strip()
SMTP_PASSWORD = os.environ.get('SMTP_PASSWORD', '')
SMTP_FROM = (os.environ.get('SMTP_FROM') or (SMTP_USER if '@' in SMTP_USER else '')).strip()
TIMEZONE = (os.environ.get('TIMEZONE') or 'Europe/Lisbon').strip()      # for the reminder's day and time
PAGE_SIZE = int(os.environ.get('PAGE_SIZE', '48'))

# Subject areas: the code is internal (database, filters); folders and pages use the name only.
AREAS = {
    '01': 'Theory & Criticism', '02': 'Art', '03': 'Design & HCI', '04': 'Games & Virtual Worlds',
    '05': 'Sound & Music', '06': 'Research Methods', '07': 'Technology', '08': 'Proceedings & Journals',
    '09': 'Theses', '10': 'Literature', '11': 'Comics', '12': 'Psychology & Cognition',
    '20': 'Audiobooks', '90': 'Personal',
}
UNSORTED = 'Unsorted'       # folder of works without a subject area
TYPES = ['book', 'book-edited', 'chapter', 'article-journal', 'paper-conference', 'proceedings', 'thesis',
         'report', 'manual', 'standard', 'webpage', 'slides', 'fiction', 'comic', 'audiobook', 'image-set',
         'personal', 'other']
FORMS = ['non-fiction', 'fiction']
VIEWABLE = {'pdf': 'pdf', 'epub': 'book', 'mobi': 'book', 'azw3': 'book', 'azw': 'book', 'fb2': 'book',
            'cbz': 'comic', 'cbr': 'comic', 'jpg': 'image', 'png': 'image', 'gif': 'image', 'webp': 'image',
            'txt': 'text', 'html': 'text', 'htm': 'text', 'mp3': 'audio', 'm4a': 'audio', 'm4b': 'audio'}
