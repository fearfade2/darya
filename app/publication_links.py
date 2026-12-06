"""Remove affiliate attribution from links included in publications."""
import re
from urllib.parse import unquote, unquote_plus, urlsplit, urlunsplit


REFERRAL_KEYS = frozenset({
    'ref', 'refid', 'ref_id', 'refcode', 'ref_code', 'referral', 'referral_id',
    'referral_code', 'referrer', 'referer', 'affiliate', 'affiliate_id', 'aff',
    'affid', 'aff_id', 'partner', 'partner_id', 'invite_code', 'invitation_code', 'via',
})
REFERRAL_PATH = re.compile(
    r'^(?:ref|referral|refer|affiliate|aff)(?:[=_-][a-z0-9_-]+)?$', re.I)
COMPACT_REFERRAL_PATH = re.compile(
    r'^ref(?!erenc|und|actor|orm|resh|rigerat|lect|ine|uge)[a-z0-9_-]{3,}$', re.I)


def clean_referral_url(value):
    try:
        parsed = urlsplit(value)
    except ValueError:
        return value
    if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
        return value
    if parsed.hostname.casefold() in {'t.me', 'telegram.me', 'www.t.me'}:
        return value
    query = []
    for part in parsed.query.split('&'):
        key = unquote_plus(part.split('=', 1)[0]).casefold().replace('-', '_')
        if key not in REFERRAL_KEYS and not key.startswith(('utm_', 'referral_', 'affiliate_')):
            if part:
                query.append(part)
    segments = parsed.path.split('/')
    path = parsed.path
    for index, segment in enumerate(segments):
        decoded = unquote(segment)
        compact_root = index == 1 and not any(segments[index+1:]) and COMPACT_REFERRAL_PATH.fullmatch(decoded)
        if REFERRAL_PATH.fullmatch(decoded) or compact_root:
            path = '/'.join(segments[:index]) or '/'
            break
    return urlunsplit((parsed.scheme, parsed.netloc, path, '&'.join(query), parsed.fragment))


def clean_publication_links(text):
    def replace(match):
        value = match[0]
        url = value.rstrip('.,;!…')
        while url.endswith(')') and url.count(')') > url.count('('):
            url = url[:-1]
        return clean_referral_url(url) + value[len(url):]
    return re.sub(r'https?://[^\s<>"`«»]+', replace, text)
