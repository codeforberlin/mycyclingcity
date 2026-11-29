#!/bin/bash
#
# MyCyclingCity Backup Script
# Sichert Datenbank und wichtige Daten (ohne Logfiles) via rsync über SSH
#
# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

set -euo pipefail

# Farben für Ausgabe
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# Konfiguration laden
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_CONFIG_FILE="${SCRIPT_DIR}/backup_mcc.conf"

# Hilfe anzeigen (muss vor Parameter-Verarbeitung definiert sein)
show_help() {
    cat << EOF
MyCyclingCity Backup Script

Verwendung:
    $0 [OPTIONEN] [KONFIGURATIONSDATEI]

Optionen:
    -h, --help          Zeigt diese Hilfe an
    KONFIGURATIONSDATEI Optional: Pfad zur Konfigurationsdatei
                        (Standard: ${DEFAULT_CONFIG_FILE})

Beispiele:
    # Standard-Konfiguration verwenden
    $0

    # Eigene Konfigurationsdatei angeben (absoluter Pfad)
    $0 /path/to/backup_mcc.conf

    # Eigene Konfigurationsdatei angeben (relativ zum Script-Verzeichnis)
    $0 custom_backup.conf

Hinweis:
    Die Konfigurationsdatei muss die folgenden Variablen enthalten:
    - SSH_HOST          Hostname oder IP des Backup-Servers
    - SSH_USER          Benutzername für SSH-Verbindung
    - REMOTE_BACKUP_DIR Zielverzeichnis auf dem Remote-Server
    - SSH_PORT          Optional: SSH-Port (Standard: 22)
    - SSH_KEY           Optional: Pfad zu SSH-Private-Key

Modi:
    --local-only        Nur lokales DB-Backup (pg_dump/SQLite), kein SSH/rsync
                        (Standard im Web-Container; SSH-Keys bleiben auf dem Host)
    --remote-only       Nur SSH/rsync vorhandener Archive + Media (Host-Cron als mccweb)

EOF
}

# Parameter verarbeiten
MCC_BACKUP_LOCAL_ONLY="${MCC_BACKUP_LOCAL_ONLY:-0}"
MCC_BACKUP_REMOTE_ONLY="${MCC_BACKUP_REMOTE_ONLY:-0}"
CONFIG_FILE=""
while [[ $# -gt 0 ]]; do
    case $1 in
        -h|--help)
            show_help
            exit 0
            ;;
        --local-only)
            MCC_BACKUP_LOCAL_ONLY=1
            shift
            ;;
        --remote-only)
            MCC_BACKUP_REMOTE_ONLY=1
            shift
            ;;
        *)
            if [[ -z "${CONFIG_FILE}" ]]; then
                CONFIG_FILE="$1"
                # Prüfe ob absoluter oder relativer Pfad
                if [[ ! "${CONFIG_FILE}" =~ ^/ ]]; then
                    # Relativer Pfad - mache absolut relativ zum Script-Verzeichnis
                    CONFIG_FILE="${SCRIPT_DIR}/${CONFIG_FILE}"
                fi
            else
                echo "Fehler: Unbekannter Parameter: $1" >&2
                echo "Verwenden Sie -h oder --help für Hilfe" >&2
                exit 1
            fi
            ;;
    esac
    shift
done

if [[ "${MCC_BACKUP_LOCAL_ONLY}" == "1" && "${MCC_BACKUP_REMOTE_ONLY}" == "1" ]]; then
    echo "Fehler: --local-only und --remote-only schließen sich aus" >&2
    exit 1
fi

# Im Container nur lokale Archive (SSH-Keys und rsync laufen auf dem Host als mccweb)
if [[ "${MCC_BACKUP_LOCAL_ONLY}" != "1" && "${MCC_BACKUP_REMOTE_ONLY}" != "1" ]]; then
    if [[ -f "/.dockerenv" ]] && [[ "${MCC_BACKUP_LOCAL_ONLY_AUTO:-1}" == "1" ]]; then
        MCC_BACKUP_LOCAL_ONLY=1
    fi
fi

# Standard-Konfiguration verwenden, wenn keine angegeben
if [[ -z "${CONFIG_FILE}" ]]; then
    CONFIG_FILE="${DEFAULT_CONFIG_FILE}"
fi

# Produktionsumgebung erkennen
# In Produktion: Anwendung in /data/appl/mcc/mcc-web, Daten in /data/var/mcc
if [[ "${SCRIPT_DIR}" == *"/data/appl/mcc/mcc-web"* ]] || [[ -d "/data/appl/mcc/mcc-web" ]]; then
    # Produktionsumgebung
    BACKUP_SOURCE_BASE="/data/var/mcc"
else
    # Entwicklungsumgebung (Fallback)
    BACKUP_SOURCE_BASE="/data/var/mcc"
fi

# Standard-Konfiguration
MCC_WEB_DIR="${MCC_WEB_DIR:-$(cd "${SCRIPT_DIR}/.." && pwd)}"
if [[ -z "${MCC_PYTHON:-}" ]]; then
    if [[ -x "/data/appl/mcc/venv/bin/python" ]]; then
        MCC_PYTHON="/data/appl/mcc/venv/bin/python"
    else
        MCC_PYTHON="$(command -v python3 2>/dev/null || true)"
    fi
fi
BACKUP_DB_DIR="${BACKUP_SOURCE_BASE}/backups/database"
BACKUP_MEDIA_PATH="${BACKUP_SOURCE_BASE}/media"
BACKUP_LOCAL_DIR="${BACKUP_SOURCE_BASE}/backups"
BACKUP_RETENTION_DAYS=30

# SSH-Konfiguration (wird aus Config-Datei geladen)
SSH_HOST=""
SSH_USER=""
SSH_PORT="22"
REMOTE_BACKUP_DIR=""
SSH_KEY=""

# Logging
LOG_DIR="${BACKUP_SOURCE_BASE}/logs"
LOG_FILE="${LOG_DIR}/backup_$(date +%Y%m%d).log"
MAX_LOG_AGE_DAYS=90

# Funktionen
log() {
    local level="$1"
    shift
    local message="$*"
    local timestamp=$(date '+%Y-%m-%d %H:%M:%S')
    local log_line="[${timestamp}] [${level}] ${message}"
    # Schreibe in Log-Datei
    echo "${log_line}" >> "${LOG_FILE}"
    # Schreibe auf stderr (nicht stdout, damit es nicht in Variablen übernommen wird)
    echo "${log_line}" >&2
}

log_info() {
    log "INFO" "$@"
    echo -e "${GREEN}[INFO]${NC} $*" >&2
}

log_warn() {
    log "WARN" "$@"
    echo -e "${YELLOW}[WARN]${NC} $*" >&2
}

log_error() {
    log "ERROR" "$@"
    echo -e "${RED}[ERROR]${NC} $*" >&2
}

# Konfigurationsdatei laden
load_config() {
    if [[ ! -f "${CONFIG_FILE}" ]]; then
        local data_conf="${BACKUP_SOURCE_BASE}/backup_mcc.conf"
        if [[ -f "${data_conf}" ]]; then
            log_info "Konfiguration nicht unter ${CONFIG_FILE}; nutze ${data_conf}"
            CONFIG_FILE="${data_conf}"
        fi
    fi
    if [[ ! -f "${CONFIG_FILE}" ]]; then
        if [[ "${MCC_BACKUP_LOCAL_ONLY}" == "1" ]]; then
            log_info "Keine Konfigurationsdatei — lokales Backup mit Standard-Aufbewahrung (${BACKUP_RETENTION_DAYS} Tage)"
            return 0
        fi
        log_error "Konfigurationsdatei nicht gefunden: ${CONFIG_FILE}"
        log_error "Bitte erstellen Sie die Datei basierend auf backup_mcc.conf.example"
        log_error "Oder geben Sie eine gültige Konfigurationsdatei als Parameter an:"
        log_error "  $0 /path/to/backup_mcc.conf"
        log_error "Verwenden Sie -h oder --help für weitere Informationen"
        exit 1
    fi
    
    log_info "Verwende Konfigurationsdatei: ${CONFIG_FILE}"

    # Konfiguration einlesen
    source "${CONFIG_FILE}"

    if [[ -n "${BACKUP_RETENTION_DAYS:-}" ]]; then
        BACKUP_RETENTION_DAYS="${BACKUP_RETENTION_DAYS}"
    fi

    if [[ "${MCC_BACKUP_LOCAL_ONLY}" == "1" ]]; then
        log_info "Modus: nur lokales Backup (kein SSH/rsync im Container)"
        return 0
    fi

    # Pflichtfelder prüfen
    if [[ -z "${SSH_HOST:-}" ]]; then
        log_error "SSH_HOST nicht in Konfiguration definiert"
        exit 1
    fi
    if [[ -z "${SSH_USER:-}" ]]; then
        log_error "SSH_USER nicht in Konfiguration definiert"
        exit 1
    fi
    if [[ -z "${REMOTE_BACKUP_DIR:-}" ]]; then
        log_error "REMOTE_BACKUP_DIR nicht in Konfiguration definiert"
        exit 1
    fi

    log_info "Konfiguration geladen: ${SSH_USER}@${SSH_HOST}:${SSH_PORT} -> ${REMOTE_BACKUP_DIR}"
}

# Verzeichnisse erstellen
setup_directories() {
    mkdir -p "${LOG_DIR}"
    mkdir -p "${BACKUP_LOCAL_DIR}"
    mkdir -p "${BACKUP_DB_DIR}"
}

# Alte Logs aufräumen
cleanup_old_logs() {
    if [[ -d "${LOG_DIR}" ]]; then
        find "${LOG_DIR}" -name "backup_*.log" -type f -mtime +${MAX_LOG_AGE_DAYS} -delete 2>/dev/null || true
    fi
}

# Datenbank-Backup erstellen (SQLite-Datei oder PostgreSQL pg_dump)
backup_database() {
    log_info "Starte Datenbank-Backup (Engine via Django)..."

    if [[ ! -x "${MCC_PYTHON}" ]] && ! command -v "${MCC_PYTHON}" &>/dev/null; then
        MCC_PYTHON="$(command -v python3 || true)"
    fi
    if [[ -z "${MCC_PYTHON}" || ! -f "${MCC_WEB_DIR}/utils/backup_database.py" ]]; then
        log_error "Backup helper nicht verfügbar: ${MCC_WEB_DIR}/utils/backup_database.py"
        return 1
    fi

    local backup_path
    if backup_path="$("${MCC_PYTHON}" "${MCC_WEB_DIR}/utils/backup_database.py" \
        --project-dir "${MCC_WEB_DIR}" \
        --backup-dir "${BACKUP_DB_DIR}" \
        --keep-days "${BACKUP_RETENTION_DAYS}" \
        --print-path)"; then
        backup_path=$(echo "${backup_path}" | tail -1 | tr -d '\n\r' | xargs)
        if [[ -z "${backup_path}" || ! -f "${backup_path}" ]]; then
            log_error "Datenbank-Backup fehlgeschlagen (kein Archiv)"
            return 1
        fi
        log_info "Datenbank-Backup erstellt: ${backup_path}"
        printf "%s" "${backup_path}"
        return 0
    fi
    log_error "Fehler beim Erstellen des Datenbank-Backups"
    return 1
}

# Alte lokale Backups aufräumen
cleanup_old_backups() {
    log_info "Räume alte Backups auf (älter als ${BACKUP_RETENTION_DAYS} Tage)..."
    
    if [[ -d "${BACKUP_LOCAL_DIR}" ]]; then
        local deleted_count=$(find "${BACKUP_DB_DIR}" -name "db_backup_*" -type f -mtime +${BACKUP_RETENTION_DAYS} -delete -print 2>/dev/null | wc -l)
        if [[ ${deleted_count} -gt 0 ]]; then
            log_info "${deleted_count} alte Backup-Dateien gelöscht"
        fi
    fi
}

# rsync über SSH ausführen
sync_to_remote() {
    local source_path="$1"
    local remote_path="$2"
    local description="$3"
    
    log_info "Synchronisiere ${description}..."

    # SSH-Verbindung testen
    local ssh_cmd="ssh -p ${SSH_PORT} ${SSH_KEY:+-i ${SSH_KEY}} -o StrictHostKeyChecking=no -o ConnectTimeout=10"
    local remote_dir=$(dirname "${remote_path}")
    
    # Remote-Verzeichnis erstellen falls nicht vorhanden
    if ! ${ssh_cmd} "${SSH_USER}@${SSH_HOST}" "mkdir -p ${remote_dir}" 2>/dev/null; then
        log_error "SSH-Verbindung fehlgeschlagen oder Zielverzeichnis konnte nicht erstellt werden"
        return 1
    fi

    # rsync Optionen (ohne --delete für einzelne Dateien)
    local rsync_opts=(
        -avz
        --progress
        -e "ssh -p ${SSH_PORT} ${SSH_KEY:+-i ${SSH_KEY}} -o StrictHostKeyChecking=no"
    )

    # rsync ausführen
    if rsync "${rsync_opts[@]}" "${source_path}" "${SSH_USER}@${SSH_HOST}:${remote_path}"; then
        log_info "${description} erfolgreich synchronisiert"
        return 0
    else
        log_error "Fehler beim Synchronisieren von ${description}"
        return 1
    fi
}

# Media-Verzeichnis synchronisieren (ohne Logfiles)
sync_media() {
    if [[ ! -d "${BACKUP_MEDIA_PATH}" ]]; then
        log_warn "Media-Verzeichnis nicht gefunden: ${BACKUP_MEDIA_PATH}"
        return 1
    fi

    local remote_media_path="${REMOTE_BACKUP_DIR}/media"
    
    # rsync mit Excludes für Logfiles und Log-Verzeichnisse
    # WICHTIG: Logs werden nicht gesichert, da eine Log-Rotation konfiguriert ist
    local rsync_opts=(
        -avz
        --delete
        --progress
        --exclude='*.log'
        --exclude='*.log.*'
        --exclude='*.log.[0-9]*'
        --exclude='logs/'
        --exclude='**/logs/'
        --exclude='**/logs/**'
        --exclude='*.tmp'
        --exclude='*.temp'
        -e "ssh -p ${SSH_PORT} ${SSH_KEY:+-i ${SSH_KEY}} -o StrictHostKeyChecking=no"
    )

    log_info "Synchronisiere Media-Verzeichnis (ohne Logfiles - Log-Rotation ist konfiguriert)..."

    if rsync "${rsync_opts[@]}" "${BACKUP_MEDIA_PATH}/" "${SSH_USER}@${SSH_HOST}:${remote_media_path}/"; then
        log_info "Media-Verzeichnis erfolgreich synchronisiert"
        return 0
    else
        log_error "Fehler beim Synchronisieren des Media-Verzeichnisses"
        return 1
    fi
}

# Push recent DB archives created on the host (container writes under BACKUP_DB_DIR).
sync_recent_database_backups() {
    log_info "Synchronisiere lokale Datenbank-Archive (max. Alter: 2 Tage)..."
    local synced=0
    local f remote_db_backup_path
    while IFS= read -r -d '' f; do
        remote_db_backup_path="${REMOTE_BACKUP_DIR}/backups/database/$(basename "${f}")"
        if sync_to_remote "${f}" "${remote_db_backup_path}" "Datenbank-Backup"; then
            synced=$((synced + 1))
        else
            log_warn "Remote-Sync fehlgeschlagen: ${f}"
        fi
        for ext in "-wal" "-shm"; do
            local sidecar="${f}${ext}"
            if [[ -f "${sidecar}" ]]; then
                sync_to_remote "${sidecar}" "${remote_db_backup_path}${ext}" "Datenbank-Backup${ext}" \
                    || log_warn "Remote-Sync fehlgeschlagen: ${sidecar}"
            fi
        done
    done < <(find "${BACKUP_DB_DIR}" -maxdepth 1 -type f \( -name 'db_backup_*.dump' -o -name 'db_backup_*.sqlite3' -o -name 'db_backup_*.gz' -o -name 'db_backup_*.sql.gz' \) -mtime -2 -print0 2>/dev/null || true)
    if [[ "${synced}" -eq 0 ]]; then
        log_warn "Keine aktuellen DB-Archive zum Sync unter ${BACKUP_DB_DIR}"
        return 1
    fi
    return 0
}

# Hauptfunktion
main() {
    local start_time=$(date +%s)
    log_info "=== MyCyclingCity Backup gestartet ==="
    if [[ "${MCC_BACKUP_LOCAL_ONLY}" == "1" ]]; then
        log_info "Modus: --local-only"
    elif [[ "${MCC_BACKUP_REMOTE_ONLY}" == "1" ]]; then
        log_info "Modus: --remote-only (SSH/rsync auf dem Host)"
    fi
    log_info "HINWEIS: Log-Verzeichnis (/data/var/mcc/logs) wird NICHT gesichert - Log-Rotation ist konfiguriert"
    
    # Konfiguration laden
    load_config
    
    # Verzeichnisse erstellen
    setup_directories
    
    # Alte Logs aufräumen
    # HINWEIS: Das gesamte logs-Verzeichnis (/data/var/mcc/logs) wird NICHT gesichert,
    # da eine Log-Rotation (logrotate) konfiguriert ist
    cleanup_old_logs
    
    if [[ "${MCC_BACKUP_REMOTE_ONLY}" != "1" ]]; then
        # Datenbank-Backup erstellen
        local db_backup_path
        if db_backup_path=$(backup_database); then
            db_backup_path=$(echo "${db_backup_path}" | tail -1 | tr -d '\n\r' | xargs)
            log_info "Lokales Datenbank-Backup: ${db_backup_path}"
            if [[ "${MCC_BACKUP_LOCAL_ONLY}" != "1" ]]; then
                local remote_db_backup_path="${REMOTE_BACKUP_DIR}/backups/database/$(basename "${db_backup_path}")"
                sync_to_remote "${db_backup_path}" "${remote_db_backup_path}" "Datenbank-Backup" \
                    || log_warn "Remote-Sync Datenbank-Backup fehlgeschlagen (lokale Datei bleibt unter ${db_backup_path})"
                for ext in "-wal" "-shm"; do
                    local local_file="${db_backup_path}${ext}"
                    if [[ -f "${local_file}" ]]; then
                        sync_to_remote "${local_file}" "${remote_db_backup_path}${ext}" "Datenbank-Backup${ext}" \
                            || log_warn "Remote-Sync Datenbank-Backup${ext} fehlgeschlagen"
                    fi
                done
            fi
        else
            log_warn "Datenbank-Backup übersprungen"
        fi
        cleanup_old_backups
    else
        sync_recent_database_backups || log_warn "Datenbank-Remote-Sync unvollständig"
    fi
    
    if [[ "${MCC_BACKUP_LOCAL_ONLY}" != "1" ]]; then
        sync_media || log_warn "Remote-Sync Media fehlgeschlagen"
    fi
    
    # Zusammenfassung
    local end_time=$(date +%s)
    local duration=$((end_time - start_time))
    log_info "=== Backup abgeschlossen (Dauer: ${duration}s) ==="
    exit 0
}

# Script ausführen
main "$@"
