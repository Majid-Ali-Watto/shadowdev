"""The Server tab: the settings of ShadowDev itself (models/server.py)."""
from ..models.server import GROUPS, Setting
from .components import confirm, esc


def _field(setting: Setting, saved: str) -> str:
    field = f"server-{setting.name}"
    if setting.secret:
        value = f'type="password" placeholder="{"saved: type another to replace it" if saved else esc(setting.default)}"'
    else:
        value = f'value="{esc(saved)}" placeholder="{esc(setting.default)}"'
    clear = (f'<label class="choice"><input type="checkbox" name="clear:{setting.name}"><span>Remove it</span></label>'
             if setting.secret and saved else "")
    return f"""<div class="setting">
  <div class="setting-text"><label for="{field}">{esc(setting.label)}</label>
    <p class="hint" id="{field}-hint">{esc(setting.hint)}</p></div>
  <div><input id="{field}" name="{setting.name}" {value} maxlength="2000" spellcheck="false" autocomplete="off"
    aria-describedby="{field}-hint">{clear}</div>
</div>"""


def server_panel(values: dict[str, str], hidden: str) -> str:
    """`values`: ServerSettingsService.shown; of a secret only that it is saved."""
    groups = "".join(f'<h4 class="setting-group">{esc(heading)}</h4><p class="hint">{esc(about)}</p>'
                     + "".join(_field(s, values.get(s.name, "")) for s in settings) for heading, about, settings in GROUPS)
    return f"""<section class="card limits">
  <div class="card-head"><h3>Server</h3></div>
  <p class="muted">Every field is optional: empty is the usual value. They are kept in ShadowDev's database, encrypted with a key
    only you can read, and used from the next run or request.</p>
  <form method="post" action="/server"{confirm("Save the server's settings?", "Runs that start from now on use them.", "Save", danger=False)}>{hidden}
{groups}
<div class="actions"><button>Save server settings</button></div>
  </form>
</section>"""
