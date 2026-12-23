"""Where the service finds the files it serves. The Docker image keeps the repository's layout."""
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[1]
APP_ROOT = SERVER_DIR.parents[1]
AGENT_DIR = APP_ROOT / 'agent'
FRONTEND_DIR = APP_ROOT / 'frontend'
ADMIN_DIR = FRONTEND_DIR / 'admin'
SITE_DIR = FRONTEND_DIR / 'site'
FORWARDING_DIST = FRONTEND_DIR / 'forwarding' / 'dist'
KEEP_FOCUS_SCRIPT = FRONTEND_DIR / 'keep-focus.js'
DATA_DIR = SERVER_DIR / 'data'
AGENT_SCRIPT = AGENT_DIR / 'agent.py'

RESET_PASSWORD_COMMAND = f'cd {SERVER_DIR} && python3 -m hop reset-password'

# Files served as they are, by address.
STATIC_FILES = {
    '/': SITE_DIR / 'fallback' / 'index.html',
    '/ui.js': SITE_DIR / 'fallback' / 'ui.js',
    '/ui.css': SITE_DIR / 'fallback' / 'ui.css',
    '/admin': ADMIN_DIR / 'admin.html',
    '/admin.css': ADMIN_DIR / 'admin.css',
    '/favicon.svg': FRONTEND_DIR / 'favicon.svg',
    '/favicon.ico': FRONTEND_DIR / 'favicon.ico',
    '/agent.py': AGENT_SCRIPT,
    '/enroll.sh': AGENT_DIR / 'install.sh',
    '/uninstall-agent.sh': AGENT_DIR / 'uninstall.sh',
    '/update-agent.sh': AGENT_DIR / 'update.sh',
    '/hop-agent.service': AGENT_DIR / 'hop-agent.service',
    '/forwarding.sh': AGENT_DIR / 'forwarding.sh',
    '/uninstall-forwarding.sh': AGENT_DIR / 'uninstall-forwarding.sh',
}

# The admin page's script: js/<name>.js in this order and keep-focus.js, served as one /admin.js.
ADMIN_SCRIPTS = (
    'theme', 'common', 'flags', 'page', 'chips', 'machine-checks', 'machine-form', 'session', 'overview', 'live',
    'machines', 'audit', 'forwarding', 'navigation', 'enrollment', 'machine-actions', 'latency-targets', 'custom-latency',
    'check-settings', 'check-tasks', 'block-check', 'select', 'account', 'machine-order', 'agent-upgrade', 'system',
)
