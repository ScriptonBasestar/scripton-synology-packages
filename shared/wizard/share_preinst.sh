#!/bin/sh
if ! /usr/bin/python3 -I -B -c 'import json, pathlib, re, sys; sys.exit(sys.version_info < (3, 8))'; then
    echo "DSM Python 3.8 or later is required for package setup." >&2
    exit 1
fi
# Recheck the selected share before DSM provisions the data-share resource.
if [ "${SYNOPKG_PKG_STATUS:-}" = INSTALL ]; then
    case "${wizard_share_choice:-}" in
        ''|default) ;;
        select|create)
            share_name=${wizard_share_name:-}
            case "$share_name" in
                ''|.*|*/*|*[!a-zA-Z0-9_\ -]*|' '*|*' ')
                    echo "Invalid shared folder name. Check the installation wizard." >&2
                    exit 1 ;;
            esac
            found=no
            for volume in /volume[0-9]* /volumeUSB[0-9]*; do
                if [ -e "$volume/$share_name" ] || [ -L "$volume/$share_name" ]; then
                    found=yes
                    break
                fi
            done
            case "$wizard_share_choice:$found" in
                create:yes)
                    echo "Share already exists. Select it or choose another name." >&2
                    exit 1 ;;
                select:no)
                    echo "Selected share is missing. Refresh the list and select it again." >&2
                    exit 1 ;;
                select:yes)
                    if [ ! -d "$volume/$share_name" ] || [ -L "$volume/$share_name" ]; then
                        echo "Selected share is not a directory. Select an existing shared folder." >&2
                        exit 1
                    fi ;;
            esac ;;
        *)
            echo "Unknown shared folder choice. Check the installation wizard." >&2
            exit 1 ;;
    esac
fi
