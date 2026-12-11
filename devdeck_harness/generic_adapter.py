import re
import shlex

from .adapters import _CliAdapter, classify as _base_classify

_PLACEHOLDERS = ("{brief}", "{prompt}", "{}")


def _matches_any(patterns, text):
    if not text:
        return False
    lowered = text.lower()
    for pattern in patterns:
        if not pattern:
            continue
        if pattern.lower() in lowered:
            return True
        try:
            if re.search(pattern, text, re.I):
                return True
        except re.error:
            continue
    return False


def _pattern_list(cfg, *keys):
    for key in keys:
        if key in cfg:
            value = cfg[key]
            break
    else:
        return []
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)) and all(
        isinstance(p, str) for p in value
    ):
        return list(value)
    raise ValueError(f"{keys[0]}: must be a string or a list of strings")


def _template_parts(template):
    if isinstance(template, str):
        parts = shlex.split(template)
    elif isinstance(template, (list, tuple)):
        if not all(isinstance(p, str) for p in template):
            raise ValueError("command_template: must be a list of strings")
        parts = list(template)
    else:
        raise ValueError(
            "command_template: must be a command string or a list of strings"
        )
    if not parts:
        raise ValueError("command_template: must not be empty")
    return parts


class GenericAdapter(_CliAdapter):
    """A coder CLI declared in config instead of hardcoded (DESIGN §11.9)."""

    def __init__(
        self,
        name,
        command_template,
        quota_error_patterns=(),
        auth_error_patterns=(),
        which=None,
    ):
        super().__init__(which=which)
        self.name = name
        self.command_template = command_template
        self._template = _template_parts(command_template)
        self.binary = self._template[0]
        self.quota_error_patterns = list(quota_error_patterns)
        self.auth_error_patterns = list(auth_error_patterns)

    def command(self, brief):
        argv = []
        substituted = False
        for part in self._template:
            placeholder = next(
                (p for p in _PLACEHOLDERS if p in part), None
            )
            if placeholder is None:
                argv.append(part)
            else:
                substituted = True
                argv.append(part.replace(placeholder, brief))
        if not substituted:
            argv.append(brief)
        return argv

    def classify(self, exit_code, stdout, stderr):
        if exit_code == 0:
            return "OK"
        if _matches_any(self.auth_error_patterns, stderr or ""):
            return "AUTH"
        if _matches_any(self.quota_error_patterns, stderr or ""):
            return "QUOTA"
        return _base_classify(self.name, exit_code, stdout, stderr, False)

    def run(self, brief, workdir, cap_s):
        result = super().run(brief, workdir, cap_s)
        if result.timed_out or not result.started:
            return result
        result.outcome = self.classify(
            result.exit_code, result.stdout, result.stderr
        )
        return result


def build_adapter_from_config(cfg, which=None):
    if not isinstance(cfg, dict):
        raise ValueError("adapter config: must be a dict")
    name = cfg.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name: missing or invalid")
    template = cfg.get("command_template", cfg.get("command"))
    if template is None or template == "" or template == []:
        raise ValueError("command_template: missing or invalid")
    quota = _pattern_list(cfg, "quota_error_patterns", "quota_patterns")
    auth = _pattern_list(cfg, "auth_error_patterns", "auth_patterns")
    return GenericAdapter(name, template, quota, auth, which=which)
