from app.speech_protocol import Recognition, Transcript


def test_interim_snapshots_and_final_are_scoped_to_a_connection():
    transcript = Transcript("session-a", "stream-a")
    assert transcript.update(Recognition(0, "重庆", False)) == {
        "type": "interim", "session_id": "session-a", "segment_id": "stream-a-0", "revision": 1, "text": "重庆",
    }
    assert transcript.update(Recognition(0, "重庆", False)) is None
    assert transcript.update(Recognition(0, "重庆也可", False)) == {
        "type": "interim", "session_id": "session-a", "segment_id": "stream-a-0", "revision": 2, "text": "重庆也可",
    }
    final = Recognition(0, "重庆也可以考虑。", True)
    assert transcript.update(final) == {
        "type": "final", "session_id": "session-a", "segment_id": "stream-a-0", "text": "重庆也可以考虑。",
    }
    assert transcript.update(final) is None
    assert transcript.update(Recognition(0, "过期临时结果", False)) is None
    assert transcript.update(Recognition(1, "成都", False))["revision"] == 1
    assert Transcript("session-a", "stream-b").update(final)["segment_id"] == "stream-b-0"
    assert Transcript("session-b", "stream-c").update(final)["session_id"] == "session-b"


def test_empty_final_clears_interim_without_inventing_text():
    transcript = Transcript("session", "stream")
    assert transcript.update(Recognition(0, "", True)) is None
    transcript.update(Recognition(1, "成都", False))
    assert transcript.update(Recognition(1, " ", True)) == {
        "type": "final", "session_id": "session", "segment_id": "stream-1", "text": "",
    }
