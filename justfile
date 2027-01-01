set shell := ["bash", "-eu", "-c"]

export CARGO_BUILD_JOBS := "3"
export CARGO_PROFILE_DEV_DEBUG := "0"
export CARGO_INCREMENTAL := "0"

build:
    cd compositor && cargo build

release:
    cd compositor && cargo build --release

dev:
    ./scripts/dev-nested.sh --build

shell:
    PYTHONPATH=shell python3 -m zde_shell

check-python:
    python3 -m compileall -q shell/zde_shell

tune-dry:
    sudo ./scripts/tune-system.sh --dry-run
