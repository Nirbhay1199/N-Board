"""Launch the Sound Board Windows app, or run the original CLI demo."""

import sys


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "--cli":
        from audio_engine import AudioEngine, SourceType

        URL = "https://youtu.be/JGwWNGJdvx8?si=fIrSt23Ug-M6hUi1"
        engine = AudioEngine()
        engine.start_engine()
        print("Playing demo YouTube clip mixed with mic. Ctrl+C to stop.")
        try:
            engine.play_slot("demo", URL, SourceType.YOUTUBE)
            while True:
                import time

                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            engine.stop_engine()
    else:
        from soundboard_app import main as run_app

        run_app()


if __name__ == "__main__":
    main()
