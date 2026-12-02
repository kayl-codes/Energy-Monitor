// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Letzte Einstellungen und Ansicht in einem Cookie (ein Jahr), damit die Seite so startet,
// wie sie verlassen wurde. Ohne Cookies (gesperrt) startet sie mit den Standardwerten.
const NAME = "energie_prefs";
const MAX_AGE_S = 365 * 24 * 3600;

export function loadPrefs() {
  try {
    const entry = document.cookie.split("; ").find((c) => c.startsWith(`${NAME}=`));
    const parsed = entry ? JSON.parse(decodeURIComponent(entry.slice(NAME.length + 1))) : {};
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

// patch: nur die geänderten Felder, der Rest bleibt erhalten
export function savePrefs(patch) {
  const next = { ...loadPrefs(), ...patch };
  try {
    document.cookie = `${NAME}=${encodeURIComponent(JSON.stringify(next))}; max-age=${MAX_AGE_S}; path=/; SameSite=Lax`;
  } catch {
    // Cookies gesperrt: die Wahl gilt nur bis zum Neuladen
  }
}
