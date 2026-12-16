import sys

if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--check-video":
        import os
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from scripts.verify_video import packaged
        sys.exit(packaged(sys.argv[2]))
    if sys.argv[1:] == ["--video-audio-worker"]:
        from linguaglass.video_audio_worker import run
        sys.exit(run())
    if len(sys.argv) == 3 and sys.argv[1] == "--health-worker":
        from linguaglass.health_worker import run_check
        sys.exit(run_check(sys.argv[2]))
    if len(sys.argv) == 3 and sys.argv[1] == "--preflight":
        from linguaglass.preflight import command
        sys.exit(command(sys.argv[2]))
    if len(sys.argv) == 3 and sys.argv[1] == "--make-transfer":
        from linguaglass.maintenance import transfer_command
        sys.exit(transfer_command(sys.argv[2]))
    if sys.argv[1:] == ["--select-version"]:
        from scripts.restore_release import choose_version
        choose_version()
    else:
        from linguaglass.app import main
        main()
