#!/usr/bin/env bash
# Future scheduler entrypoint only. This script does not install a schedule.
set -euo pipefail
: "${PROJECT_ROOT:?Set PROJECT_ROOT to the released candidate directory}"
: "${PYTHON_BIN:?Set PYTHON_BIN to the released application interpreter}"
: "${COMPLETION_LOG_DIR:?Set COMPLETION_LOG_DIR to the application log directory}"
mkdir -p "$COMPLETION_LOG_DIR"
exec flock -n "$COMPLETION_LOG_DIR/complete_due_orders.lock" \
  sh -c 'cd "$1"; exec "$2" manage.py complete_due_orders' _ "$PROJECT_ROOT" "$PYTHON_BIN" \
  >> "$COMPLETION_LOG_DIR/complete_due_orders.log" 2>&1
