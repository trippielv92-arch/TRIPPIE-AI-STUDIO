import keyring

SERVICE_NAME = "TRIPPIE_AI_STUDIO"
GEMINI_KEY_NAME = "gemini_api_key"


def save_gemini_key(api_key: str) -> None:
    api_key = api_key.strip()
    if not api_key:
        raise ValueError("API key cannot be empty.")

    keyring.set_password(SERVICE_NAME, GEMINI_KEY_NAME, api_key)

    # Verify that the operating-system keyring stored it correctly.
    saved = keyring.get_password(SERVICE_NAME, GEMINI_KEY_NAME)
    if saved != api_key:
        raise RuntimeError("Could not verify the saved API key.")


def get_gemini_key():
    return keyring.get_password(SERVICE_NAME, GEMINI_KEY_NAME)


def delete_gemini_key() -> None:
    if get_gemini_key() is not None:
        keyring.delete_password(SERVICE_NAME, GEMINI_KEY_NAME)


def has_gemini_key() -> bool:
    return bool(get_gemini_key())
