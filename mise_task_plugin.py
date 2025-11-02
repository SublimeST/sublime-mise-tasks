import logging
import os
import subprocess
import threading
from typing import Dict, List, Optional, TypedDict, cast

import sublime
import sublime_plugin

LocationCacheItem = TypedDict(
    "LocationCacheItem", {"location": str, "timestamp": float}
)


class MiseTasksRunTask(sublime_plugin.WindowCommand):
    encoding = "utf-8"
    killed = False
    proc = None
    panel = None
    panel_lock = threading.Lock()

    def __init__(self, window):
        self._logger = logging.getLogger(__name__)
        super().__init__(window)

    def is_enabled(self, kill=False):
        # The Cancel build option should only be available
        # when the process is still running
        if kill:
            return self.proc is not None and self.proc.poll() is None
        return True

    def run(self, kill=False):
        if kill:
            if self.proc:
                self.queue_write("[Killing...]\n")
                self.killed = True
                self.proc.terminate()
            return

        folders = self.window.folders()
        tasks_directory = folders[0] if len(folders) else None

        if tasks_directory is None:
            raise Exception("No directories in project")

        tasks = self.get_tasks(tasks_directory)
        self._logger.info(tasks)

        quick_panel_items = [
            sublime.QuickPanelItem(
                trigger=it["description"] or it["name"],
                annotation=it["name"],
                details=it["description"],
                kind=sublime.KIND_AMBIGUOUS,
            )
            for it in tasks
        ]

        def on_select(selected_idx):
            if selected_idx < 0:
                return

            selected_item: sublime.QuickPanelItem = quick_panel_items[selected_idx]
            task_name = selected_item.annotation

            self._logger.info(quick_panel_items[selected_idx])

            if sublime.platform() == "windows":
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            else:
                si = None

            with self.panel_lock:
                self.panel = self.window.find_output_panel("Mise Tasks")

                if not self.panel:
                    self.panel = self.window.create_output_panel("Mise Tasks")

                self.window.run_command("show_panel", {"panel": "output.Mise Tasks"})

                if self.proc is not None:
                    self.queue_write("[Wait for previous command to finish.]")
                    self.killed = True
                    self.proc.terminate()
                    self.proc = None

                self.proc = subprocess.Popen(
                    ["mise", "run", task_name],
                    cwd=tasks_directory,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    startupinfo=si,
                )

                self.killed = False

                threading.Thread(
                    target=self.read_handle, args=(self.proc.stdout,)
                ).start()

        self.window.show_quick_panel(quick_panel_items, on_select=on_select)

    def get_tasks(self, tasks_directory: str):
        directory = cast(
            Optional[str], self.window.settings().get("mise_tasks.directory")
        )
        content = cast(Optional[Dict], self.window.settings().get("mise_tasks.content"))
        locations = cast(
            Optional[List[LocationCacheItem]],
            self.window.settings().get("mise_tasks.locations"),
        )

        if (directory != tasks_directory) or (locations is None) or (content is None):
            self._logger.info("No data configured, updating")
            content = self.update_mise_tasks_content(tasks_directory)
        elif self.locations_updated(locations):
            self._logger.info("Mise Tasks updated")
            content = self.update_mise_tasks_content(tasks_directory)
        else:
            self._logger.info("Using cached data")

        return content

    def update_mise_tasks_content(self, tasks_directory: str) -> dict:
        content = self.get_mise_tasks_content(tasks_directory)
        locations_set = set([it["source"] for it in content])
        locations = list(
            {"location": it, "timestamp": os.stat(it).st_mtime} for it in locations_set
        )

        self.window.settings().set("mise_tasks.directory", tasks_directory)
        self.window.settings().set("mise_tasks.content", content)
        self.window.settings().set("mise_tasks.locations", locations)

        return content

    def get_mise_tasks_content(self, tasks_directory: str) -> dict:
        if sublime.platform() == "windows":
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        else:
            si = None

        ps = subprocess.Popen(
            ["mise", "task", "--local", "--json"],
            cwd=tasks_directory,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            startupinfo=si,
        )

        output, error_output = ps.communicate()

        if ps.returncode != 0:
            raise Exception(error_output.decode("utf-8"))
        return sublime.json.loads(output)

    def locations_updated(self, locations: List[LocationCacheItem]) -> bool:
        for location in locations:
            stat = os.stat(location["location"])
            self._logger.info(
                f"Comparing ({location['location']}): {stat.st_mtime} to {location['timestamp']}"
            )
            if stat.st_mtime > location["timestamp"]:
                return True
        return False

    def read_handle(self, handle):
        chunk_size = 2**13
        out = b""
        while True:
            try:
                data = os.read(handle.fileno(), chunk_size)
                # If exactly the requested number of bytes was
                # read, there may be more data, and the current
                # data may contain part of a multibyte char
                out += data
                if len(data) == chunk_size:
                    continue
                if data == b"" and out == b"":
                    raise IOError("EOF")
                # We pass out to a function to ensure the
                # timeout gets the value of out right now,
                # rather than a future (mutated) version
                self.queue_write(out.decode(self.encoding))
                if data == b"":
                    raise IOError("EOF")
                out = b""
            except UnicodeDecodeError as e:
                msg = "Error decoding output using %s - %s"
                self.queue_write(msg % (self.encoding, str(e)))
                break
            except IOError:
                if self.killed:
                    msg = "Cancelled"
                else:
                    msg = "Finished"
                self.queue_write("\n[%s]" % msg)
                break

        self.proc = None

    def queue_write(self, text):
        sublime.set_timeout(lambda: self.do_write(text), 1)

    def do_write(self, text):
        with self.panel_lock:
            self.panel.run_command(
                "append",
                {
                    "characters": text,
                    "scroll_to_end": True,
                    "disable_tab_translation": True,
                },
            )
