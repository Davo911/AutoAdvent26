"""Choose the affirmative cookie-banner control in public browser sessions."""

import re
from urllib.parse import urlsplit

from playwright.sync_api import Error as BrowserError


# Limit short labels such as "OK" to identifiable consent panels.
PANELS = (
    "#onetrust-banner-sdk, #usercentrics-root, #usercentrics-cmp-ui, #CybotCookiebotDialog, "
    ".kick-kcm-settings, .cmpbox, .fc-consent-root, .sp_message_container, "
    "[id*=cookie i], [class*=cookie-banner i], [class*=cookie-consent i], [class*=cookiebanner i], "
    "[class*=borlabs-cookie i], [data-nosnippet][class*=consent i]"
)
DIALOG_TEXT = re.compile(r"\bcookies?\b|einwilligungs(?:verwaltung|einstellungen)|consent preferences", re.I)
ACCEPT = re.compile(
    r"^(?:(?:alle(?:n|s)?\s+)?(?:cookies?\s+)?(?:akzeptieren|erlauben|annehmen|zustimmen|zulassen)"
    r"|(?:optionale|zusätzliche) cookies (?:aktivieren|akzeptieren|erlauben)"
    r"|(?:akzeptieren|zustimmen) und (?:weiter|schließen)|(?:auswahl )?alle erlauben"
    r"|accept(?: all)?(?: cookies)?|allow all(?: cookies)?|agree(?: and continue)?|i agree"
    r"|einverstanden|ich stimme zu|verstanden|okay|ok)[.!]?$",
    re.I,
)
KNOWN = (
    "#onetrust-accept-btn-handler, #CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll, "
    "[data-testid='uc-accept-all-button'], #uc-btn-accept-banner, "
    ".kick-kcm-settings .kcm-js-accept, .cmplz-cookiebanner .cmplz-accept"
)
ALL = re.compile(
    r"^(?:(?:alle(?:n|s)?\s+)(?:cookies?\s+)?(?:akzeptieren|erlauben|annehmen|zustimmen|zulassen)|(?:accept|allow) all(?: cookies)?)[.!]?$",
    re.I,
)
EXPLICIT = re.compile(
    r"^(?:(?:alle |optionale )?cookies (?:akzeptieren|erlauben|aktivieren|zulassen)|(?:accept|allow)(?: all)? cookies)[.!]?$",
    re.I,
)
FRAME = re.compile(
    r"cookie|consent|privacy[-_. ]?(?:center|manager)|sourcepoint|usercentrics|consensu|cmp[.-]", re.I
)
VERIFICATION = re.compile(r"captcha|turnstile|challenges\.cloudflare", re.I)


def accept_cookie_banners(page):
    """Handle visible banners including hosted CMP frames and open shadow roots."""
    for frame in page.frames:
        try:
            if frame != page.main_frame:
                if VERIFICATION.search(frame.url + " " + frame.name):
                    continue
                if urlsplit(frame.url).netloc != urlsplit(page.url).netloc:
                    element = frame.frame_element()
                    title = element.get_attribute("title") or ""
                    if not FRAME.search(" ".join((frame.url, frame.name, title))):
                        continue
            panels = frame.locator(PANELS).or_(
                frame.locator('[role="dialog"], [role="alertdialog"], dialog').filter(has_text=DIALOG_TEXT)
            )
            if frame != page.main_frame and FRAME.search(frame.url + " " + frame.name):
                panels = panels.or_(frame.locator("body").filter(has_text=DIALOG_TEXT))
            primary = (
                frame.locator(KNOWN)
                .or_(panels.get_by_role("button", name=ALL))
                .or_(frame.get_by_role("button", name=EXPLICIT))
            )
            for button in primary.all() + panels.get_by_role("button", name=ACCEPT).all():
                if not button.is_visible() or not button.is_enabled():
                    continue
                # A cookie choice may live in a consent-only form. Never submit an entry/contact form here.
                if button.evaluate("""e => {
                    const f = e.form || e.closest('form');
                    return !!f && !!f.querySelector('input:not([type]),input[type=text],input[type=email],'
                        + 'input[type=password],input[type=tel],textarea,[autocomplete=name]');
                }"""):
                    continue
                button.click(timeout=1400)
                return True
        except BrowserError:
            # A CMP can detach its own frame while saving the choice.
            continue
    return False


def watch_cookie_banners(page):
    # Playwright invokes this again if a late overlay obstructs an ordinary browser action.
    page.add_locator_handler(page.locator("body"), lambda: accept_cookie_banners(page), no_wait_after=True)
