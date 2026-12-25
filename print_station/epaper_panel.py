"""Owner of the e-paper. Every picture goes through EpaperPanel.show().

Taken over from the Collar Pet (pi/epaper_panel.py), which has the same panel.

It remembers what each pixel shows, so it can decide what the panel needs:
  - identical picture: nothing is sent
  - quick refresh: only changed pixels are driven, without flashing
  - second push: pixels that changed in the last quick refresh are driven once more
    together with the next one. One push is often a little weak; that is the shadow.
  - cleaning: a full, flashing refresh. Only when the panel is in an unknown state (start,
    error) or when somebody asks for it. 300 pictures in 300 seconds without any cleaning
    left almost no ghosts on the collar's panel (2026-12-24).

The controller drives a pixel when its "previous" and "new" memories differ. For the
second push the driver therefore reports the opposite as the previous value.
"""
import threading


class EpaperPanel:
    def __init__(self, driver_factory, after_init=None):
        self.driver_factory = driver_factory
        self.after_init = after_init or (lambda: None)
        self.lock = threading.Lock()
        self.shown = None           # all pixels as one number; None: unknown
        self.length = 0
        self.fresh = 0              # pixels that were driven only once so far
        self.changed_pixels = 0     # since the last cleaning
        self.quick_count = 0

    def show(self, image, clean=False):
        """Returns "full", "quick", or "" when the panel already shows this picture."""
        with self.lock:
            driver = self.driver_factory()
            data = bytes(driver.getbuffer(image))
            new = int.from_bytes(data, "big")
            old, fresh = self.shown, self.fresh
            full = clean or old is None or len(data) != self.length
            if not full and new == old:
                return ""
            self.shown = None       # stays unknown if anything below fails
            try:
                driver.init()
                self.after_init()
                if full:
                    driver.displayPartBaseImage(data)
                    self.fresh = self.changed_pixels = self.quick_count = 0
                else:
                    changed = new ^ old
                    again = fresh & ~changed
                    driver.displayPartial(data, (old ^ again).to_bytes(len(data), "big"))
                    self.fresh = changed
                    self.changed_pixels += bin(changed).count("1")
                    self.quick_count += 1
                self.shown, self.length = new, len(data)
            finally:
                try:
                    driver.sleep()
                finally:
                    self.after_init()
            return "full" if full else "quick"

    def settle(self):
        """The second push now, for a picture that will stay for long. Returns True if sent."""
        with self.lock:
            if self.shown is None or not self.fresh:
                return False
            shown, self.shown = self.shown, None
            driver = self.driver_factory()
            try:
                driver.init()
                self.after_init()
                driver.displayPartial(shown.to_bytes(self.length, "big"),
                                      (shown ^ self.fresh).to_bytes(self.length, "big"))
                self.fresh = 0
                self.quick_count += 1
                self.shown = shown
            finally:
                try:
                    driver.sleep()
                finally:
                    self.after_init()
            return True
