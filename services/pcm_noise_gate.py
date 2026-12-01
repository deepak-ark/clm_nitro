from collections import deque
from typing import Deque, List, Optional, Tuple


class PcmNoiseGate:
    """
    Attack/release noise gate that preserves the start of speech.

    Real speech is not a steady level: it dips between syllables and a word like
    "Yes" ends in a quiet "s". A gate that needs an UNBROKEN run of loud packets
    swallows short, soft answers entirely, which is exactly the "bot didn't hear
    me" failure. So:

    * Attack counts the span of speech activity, tolerating short dips
      (`grace_ms`) instead of resetting on the first quiet packet.
    * Quiet packets seen just before the speech (`preroll_ms`) are kept and sent
      with it, so a soft first sound is not clipped.
    * Short isolated noises (a click, a cough) still never open the gate: they do
      not last `attack_ms`.
    """

    def __init__(
        self,
        attack_ms: int,
        release_ms: int,
        grace_ms: int = 120,
        preroll_ms: int = 160,
    ):
        self.attack_ms = max(0, int(attack_ms))
        self.release_ms = max(0, int(release_ms))
        self.grace_ms = max(0, int(grace_ms))
        self.preroll_ms = max(0, int(preroll_ms))
        self.is_open = False
        self.above_since: Optional[float] = None
        self.last_above: Optional[float] = None
        self.below_since: Optional[float] = None
        self._attack_payloads: List[str] = []
        self._preroll: Deque[Tuple[float, str]] = deque()

    def _remember_quiet(self, payload: str, now: float) -> None:
        if self.preroll_ms <= 0:
            return
        self._preroll.append((now, payload))
        cutoff = now - self.preroll_ms / 1000.0
        while self._preroll and self._preroll[0][0] < cutoff:
            self._preroll.popleft()

    def _open_with_buffer(self) -> List[str]:
        self.is_open = True
        self.below_since = None
        out = [p for _, p in self._preroll] + self._attack_payloads
        self._preroll.clear()
        self._attack_payloads = []
        self.above_since = None
        self.last_above = None
        return out

    def filter(
        self, payload: str, *, rms: float, threshold: float, now: float
    ) -> List[str]:
        """Return PCM payloads to forward, in their original order."""
        loud = rms >= threshold

        # --- Gate open: forward everything until quiet for `release_ms`. ---
        if self.is_open:
            if loud:
                self.below_since = None
                return [payload]

            if self.below_since is None:
                self.below_since = now

            if (now - self.below_since) * 1000.0 >= self.release_ms:
                self.is_open = False
                self.below_since = None
                self._preroll.clear()
                return []

            return [payload]

        # --- Gate closed. ---
        if loud:
            if self.above_since is None:
                self.above_since = now
            self.last_above = now
            self._attack_payloads.append(payload)

            if (now - self.above_since) * 1000.0 >= self.attack_ms:
                return self._open_with_buffer()
            return []

        # Quiet packet while closed.
        if self.above_since is not None:
            # A dip inside a possible utterance: keep it (it is part of the word)
            # unless the quiet has lasted longer than the grace period.
            if (now - (self.last_above or now)) * 1000.0 > self.grace_ms:
                # It was only a short burst: discard the attack buffer.
                self.above_since = None
                self.last_above = None
                self._attack_payloads = []
                self._remember_quiet(payload, now)
            else:
                self._attack_payloads.append(payload)
            return []

        self._remember_quiet(payload, now)
        return []
