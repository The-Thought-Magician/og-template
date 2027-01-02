"""The model name of the app's AI provider, which every part of the mail and AI calls reports.

The name is the provider's own setting (`<provider>_model`), so the answer names the model that
really answers. When that setting is empty the name is "", and each part refuses the call in its
own error shape: no name is made up from the provider's name.
"""

import functools

from app.platforms import load

NO_MODEL = "The AI provider did not say which model answers, so no answer is sent."


@functools.cache
def model_of(provider: str) -> str:
    """The provider's model name, or "" when no provider or no model name is set."""
    if not provider:
        return ""
    module = load("ai_text", provider)
    return str(getattr(module.Settings.read(), f"{provider}_model", "") or "")
