"""Lightweight Horizon presentation widgets. No calculation dependencies."""
import base64
import math
import re
import struct
import tkinter as tk
from tkinter import ttk
import zlib

BG = "#090a0d"
PANEL = "#15171e"
DOCK = "#222631"
EDGE = "#414958"
INK = "#ffffff"
MUTED = "#cad3e2"
ACCENT = "#d9002b"
BRAND = "#ff2e52"
FIELD = "#0d1016"
SELECTION = "#551c31"


def icon_png(size=48):
    """Render the graphite Q mark once, with a red inset outline."""
    panel = (*bytes.fromhex(DOCK[1:]), 255)
    accent = (*bytes.fromhex(BRAND[1:]), 255)
    def rounded(x, y, a, b, c, d, r):
        dx = max(a + r - x, 0, x - (c - r))
        dy = max(b + r - y, 0, y - (d - r))
        return dx * dx + dy * dy <= r * r
    rows = []
    for j in range(size):
        row = bytearray([0])
        for i in range(size):
            x, y = (i + .5) * 64 / size, (j + .5) * 64 / size
            color = (0, 0, 0, 0)
            if rounded(x, y, 2, 2, 62, 62, 13):
                color = panel
                if rounded(x, y, 8, 8, 56, 56, 9) and not rounded(x, y, 10, 10, 54, 54, 7):
                    color = accent
                dist = math.hypot(x - 31, y - 30)
                if 10 <= dist <= 15 or (34 <= x <= 47 and 34 <= y <= 47 and abs(x-y) <= 2.5):
                    color = (241, 241, 243, 255)
            row.extend(color)
        rows.append(row)
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))


def write_ico(path):
    sizes = (16, 24, 32, 48, 64, 128, 256)
    images = [icon_png(size) for size in sizes]
    offset = 6 + 16 * len(sizes)
    entries = []
    for size, data in zip(sizes, images):
        entries.append(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    with open(path, "wb") as stream:
        stream.write(struct.pack("<HHH", 0, 1, len(sizes)) + b"".join(entries) + b"".join(images))


def set_icon(root):
    root._horizon_icon = tk.PhotoImage(master=root, data=base64.b64encode(icon_png()).decode("ascii"))
    root.iconphoto(True, root._horizon_icon)


def configure_styles(root, font):
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", font=(font, 10), background=BG, foreground=INK,
                    bordercolor=EDGE, lightcolor=EDGE, darkcolor=EDGE,
                    troughcolor=FIELD, selectbackground=SELECTION, selectforeground=INK,
                    fieldbackground=FIELD, insertcolor=INK, arrowcolor=MUTED)
    for name in ("TEntry", "TCombobox"):
        style.configure(name, padding=5, fieldbackground=FIELD, foreground=INK,
                        selectbackground=SELECTION, selectforeground=INK)
        style.map(name, fieldbackground=[("disabled", PANEL), ("readonly", FIELD)],
                  foreground=[("disabled", MUTED)], bordercolor=[("focus", BRAND)])
    root.option_add("*TCombobox*Listbox.background", PANEL)
    root.option_add("*TCombobox*Listbox.foreground", INK)
    root.option_add("*TCombobox*Listbox.selectBackground", SELECTION)
    root.option_add("*TCombobox*Listbox.selectForeground", INK)
    for name in ("TButton", "TMenubutton"):
        style.configure(name, padding=(12, 7), background=DOCK, foreground=INK,
                        relief="flat", borderwidth=1)
    style.map("TButton", background=[("disabled", PANEL), ("pressed", "#353d4d"), ("active", "#2c3442")],
              foreground=[("disabled", "#888893")])
    style.configure("Accent.TButton", background=ACCENT, foreground="white",
                    font=(font, 10, "bold"), bordercolor=ACCENT)
    style.map("Accent.TButton", background=[("disabled", PANEL), ("pressed", "#aa0022"), ("active", "#db002b")],
              foreground=[("disabled", MUTED)])
    style.configure("Dock.TButton", padding=(8, 7), background=BG, relief="flat", borderwidth=0,
                    font=(font, 10))
    style.map("Dock.TButton", background=[("active", DOCK)])
    style.configure("Selected.Dock.TButton", background=SELECTION, foreground=INK,
                    padding=(8, 7), borderwidth=1, bordercolor=BRAND, font=(font, 10, "bold"))
    style.map("Selected.Dock.TButton", background=[("active", "#681f37")])
    style.configure("Dock.TFrame", background=BG)
    style.configure("Plot.TFrame", background=FIELD, borderwidth=1, relief="solid")
    style.configure("Plot.TLabel", background=FIELD, foreground=MUTED)
    style.configure("Horizon.TNotebook", borderwidth=0, background=BG, padding=0)
    style.layout("Horizon.TNotebook.Tab", [])
    style.configure("Section.TLabelframe", background=PANEL, bordercolor=EDGE, relief="solid", borderwidth=1)
    style.configure("Section.TLabelframe.Label", background=PANEL, foreground=INK, font=(font, 10, "bold"))
    style.configure("Form.TLabel", background=PANEL, foreground=INK)
    style.configure("Form.TCheckbutton", background=PANEL)
    style.map("Form.TCheckbutton", background=[("active", PANEL)], foreground=[("disabled", MUTED)])
    style.configure("Treeview", rowheight=27, fieldbackground=PANEL, background=PANEL, foreground=INK)
    style.configure("Treeview.Heading", font=(font, 10, "bold"), background=DOCK, foreground=INK)
    style.map("Treeview.Heading", background=[("active", "#303036")])


def style_preview_figure(figure):
    """Apply the desktop palette to the preview figure."""
    from matplotlib.patheffects import Normal, Stroke

    figure.set_facecolor(FIELD)
    for axes in figure.axes:
        axes.set_facecolor(FIELD)
        axes.tick_params(colors=MUTED)
        axes.xaxis.label.set_color(MUTED)
        axes.yaxis.label.set_color(MUTED)
        axes.title.set_color(INK)
        for spine in axes.spines.values():
            spine.set_color(EDGE)
        axes.grid(color="#252c38", alpha=1)
        for line in axes.get_lines():
            if line.get_gid() == "geometry-outline":
                line.set_color(BRAND)
                line.set_linewidth(2)
                line.set_path_effects([Stroke(linewidth=5, foreground=BRAND, alpha=.19), Normal()])
                line.set_zorder(3)
            elif line.get_gid() == "geometry-axis":
                line.set_color("#708098")
                line.set_linestyle("--")
        for collection in axes.collections:
            if collection.get_gid() == "geometry-mesh":
                collection.set_color("#42516c")
            elif collection.get_gid() == "geometry-critical":
                collection.set_color("#80a8ef")


class ThermalSilk(tk.Canvas):
    """Decorative activity indicator, not a temperature plot or percentage."""
    def __init__(self, parent):
        super().__init__(parent, width=240, height=39, background=BG, highlightthickness=0, takefocus=0)
        self.running = False
        self.timer = None
        self.phase = 0
        # The approved wall-free silhouette: two curves and a straight connecting slope.
        points = [(10, 5), (53, 5)]
        def cubic(p0, p1, p2, p3):
            return [tuple((1-t)**3*a+3*(1-t)**2*t*b+3*(1-t)*t*t*c+t**3*d
                          for a,b,c,d in zip(p0,p1,p2,p3))
                    for t in (i/20 for i in range(1,21))]
        points += cubic((53,5),(75,5),(84,12),(97,17))
        points.append((148,26))
        points += cubic((148,26),(162,33),(172,34),(193,34))
        points.append((230,34))
        # Sample once at regular arc-length intervals so the moving highlight is uniform.
        lengths = [0.]
        for a,b in zip(points, points[1:]):
            lengths.append(lengths[-1]+math.dist(a,b))
        self.samples = []
        j = 0
        for i in range(81):
            target = lengths[-1]*i/80
            while j+1 < len(lengths)-1 and lengths[j+1] < target:
                j += 1
            f = (target-lengths[j])/(lengths[j+1]-lengths[j])
            self.samples.append(tuple(a+(b-a)*f for a,b in zip(points[j],points[j+1])))
        self.colors = []
        stops = ((0., (217,0,43)), (.36,(255,46,82)), (.68,(137,131,139)), (1.,(167,176,184)))
        for i in range(80):
            x = i/79
            for (p,a),(q,b) in zip(stops, stops[1:]):
                if p <= x <= q:
                    f = (x-p)/(q-p)
                    self.colors.append("#%02x%02x%02x" % tuple(round(u+(v-u)*f) for u,v in zip(a,b)))
                    break
        for i,(a,b) in enumerate(zip(self.samples,self.samples[1:])):
            self.create_line(*a,*b,fill=self.colors[i],width=2,capstyle="round")
        self.highlight = self.create_line(0,0,0,0,fill=BRAND,width=3,capstyle="round",joinstyle="round",state="hidden")
        self.bind("<Map>", lambda _: self._schedule())
        self.bind("<Unmap>", lambda _: self._cancel())

    def _cancel(self):
        if self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None

    def _schedule(self):
        if self.running and self.timer is None and self.winfo_ismapped():
            self.timer = self.after(85, self._tick)

    def start(self):
        self.running = True
        self.phase = 0
        self._schedule()

    def stop(self):
        self.running = False
        self._cancel()
        self.itemconfigure(self.highlight, state="hidden")

    def _tick(self):
        self.timer = None
        if not self.running or not self.winfo_ismapped():
            return
        i = self.phase % 80
        end = min(i+9, 80)
        self.coords(self.highlight, *[v for point in self.samples[i:end+1] for v in point])
        self.itemconfigure(self.highlight, fill=self.colors[min(i+4,79)], state="normal")
        self.phase = (self.phase+2) % 80
        self._schedule()


class Toast:
    """One event-driven notification; no polling and no new OS window."""
    def __init__(self, root, font):
        self.root, self.font = root, font
        self.frame = None
        self.timer = None

    def dismiss(self):
        if self.timer is not None:
            self.root.after_cancel(self.timer)
            self.timer = None
        if self.frame is not None:
            self.frame.destroy()
            self.frame = None

    def show(self, text, kind="ok"):
        self.dismiss()
        if not self.root.winfo_viewable():
            return
        color = {"ok":"#75b89b","info":"#a7b0b8","warn":"#dfb06a","error":"#e36b75"}[kind]
        self.frame = tk.Frame(self.root, background=PANEL, highlightbackground=EDGE, highlightthickness=1)
        tk.Frame(self.frame, background=color, width=3).pack(side="left", fill="y")
        tk.Label(self.frame, text=text, background=PANEL, foreground=INK, font=(self.font,10),
                 wraplength=320, justify="left", padx=12, pady=10).pack(side="left")
        tk.Button(self.frame, text="×", command=self.dismiss, background=PANEL, foreground=MUTED,
                  activebackground=DOCK, activeforeground=INK, relief="flat", bd=0).pack(side="right", padx=7)
        self.frame.place(relx=1, x=-22, y=72, anchor="ne")
        self.frame.lift()
        if kind not in ("warn", "error"):
            self.timer = self.root.after(5000, self.dismiss)


class TomlPresentation:
    """Editor adornments. Validation and application stay in DesktopApp."""
    def __init__(self, editor, parent, vertical, horizontal):
        self.editor = editor
        self.pending = None
        self.gutter = tk.Canvas(parent, width=42, background=PANEL, highlightthickness=0)
        self.gutter.grid(row=0, column=0, sticky="ns")
        editor.grid_configure(column=1)
        parent.columnconfigure(0, weight=0)
        parent.columnconfigure(1, weight=1)
        vertical.grid_configure(column=2)
        horizontal.grid_configure(column=1)
        editor.configure(background=FIELD, foreground=INK, insertbackground=INK,
                         selectbackground="#573039", selectforeground=INK, relief="flat", padx=8, pady=5,
                         yscrollcommand=lambda a,b: (vertical.set(a,b), self.draw_numbers()))
        for name,color in (("section","#df8990"),("key","#c7c7d4"),("value","#a8c6b7"),("comment","#8d8d99")):
            editor.tag_configure(name, foreground=color)
        editor.tag_configure("find", background="#573039", foreground=INK)
        editor.bind("<<Modified>>", self.changed, add="+")
        editor.bind("<Configure>", lambda _: self.draw_numbers(), add="+")
        editor.bind("<Destroy>", self.close, add="+")
        editor.edit_modified(False)
        self.highlight()

    def close(self, _=None):
        if self.pending is not None:
            self.editor.after_cancel(self.pending)
            self.pending = None

    def changed(self, _=None):
        if not self.editor.edit_modified():
            return
        self.editor.edit_modified(False)
        self.draw_numbers()
        if self.pending is not None:
            self.editor.after_cancel(self.pending)
        self.pending = self.editor.after(220, self.highlight)

    def draw_numbers(self):
        if not self.gutter.winfo_exists():
            return
        self.gutter.delete("line")
        index = self.editor.index("@0,0")
        for _ in range(1000):
            info = self.editor.dlineinfo(index)
            if info is None:
                break
            self.gutter.create_text(35, info[1]+info[3]/2, text=index.split(".")[0], anchor="e",
                                    font="TkFixedFont", fill=MUTED, tags="line")
            next_index = self.editor.index(index+"+1line")
            if not self.editor.compare(next_index, ">", index):
                break
            index = next_index

    def highlight(self):
        self.pending = None
        for tag in ("section","key","value","comment"):
            self.editor.tag_remove(tag,"1.0","end")
        for n,line in enumerate(self.editor.get("1.0","end-1c").splitlines(),1):
            stripped = line.lstrip()
            offset = len(line)-len(stripped)
            if stripped.startswith("#"):
                spans = [("comment",offset,len(line))]
            elif stripped.startswith("["):
                spans = [("section",offset,len(line))]
            else:
                match = re.match(r"\s*([\w.-]+)\s*=",line)
                spans = [("key",*match.span(1)),("value",match.end(),len(line))] if match else []
            for tag,a,b in spans:
                self.editor.tag_add(tag,f"{n}.{a}",f"{n}.{b}")
        self.draw_numbers()

    def find(self, value):
        self.editor.tag_remove("find","1.0","end")
        if not value:
            return
        start = self.editor.index("insert+1c")
        hit = self.editor.search(value,start,stopindex="end") or self.editor.search(value,"1.0",stopindex=start)
        if hit:
            end = self.editor.index(f"{hit}+{len(value)}c")
            self.editor.tag_add("find",hit,end)
            self.editor.mark_set("insert",hit)
            self.editor.see(hit)


if __name__ == "__main__":
    import sys
    write_ico(sys.argv[1])
