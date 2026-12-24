#!/usr/bin/env python3
"""FMI Print Pet offline NFC remote — PT35 keyboard/mouse-friendly 800x480 GUI.

Calls the proven ST25R3916 CLI in a subprocess. Only one RF request may be
active at a time; this avoids collisions with the PT35 NFC scanner. No Wi-Fi.
"""
import json
import os
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from PIL import Image, ImageOps, ImageTk
from pathlib import Path as _Path
sys.path.insert(0,str(_Path(__file__).resolve().parents[1]/"print_station"))
from mailbox_protocol import pack
import pt35_wifi

HERE=Path(__file__).resolve().parent
CLI=HERE/"print_pet_mailbox.py"
DEFAULT_UID=os.environ.get("PRINT_PET_UID","E00226003269825F").upper()
SECURITY=(("password","Password (WPA2 / WPA3)"),("open","Open, no password"),
          ("enterprise","User + password (congress)"))
UID_RE=re.compile(r"^[0-9A-F]{16}$")

class LinkBox(tk.Frame):
    """Covers the page during a setup exchange: looks for the tag, tests it, sends, reports."""
    def __init__(self,app,title,cancel):
        super().__init__(app,bg=app.panel,highlightthickness=2,highlightbackground=app.accent,padx=22,pady=16)
        self.app=app
        self.state="busy"
        self.angle=0
        self.columnconfigure(1,weight=1)
        self.rowconfigure(1,weight=1)
        def label(size,weight="normal",ink=app.ink):
            return tk.Label(self,bg=app.panel,fg=ink,font=("DejaVu Sans",size,weight),
                            justify="left",anchor="w",wraplength=470)
        self.icon=tk.Canvas(self,width=84,height=84,bg=app.panel,highlightthickness=0)
        self.icon.grid(row=0,column=0,rowspan=2,padx=(0,20))
        self.head=label(17,"bold")
        self.head.configure(text=title)
        self.head.grid(row=0,column=1,sticky="ew")
        self.text=label(13,ink=app.muted)
        self.text.grid(row=1,column=1,sticky="new",pady=(8,0))
        self.dots=tk.Canvas(self,width=200,height=30,bg=app.panel,highlightthickness=0)
        self.dots.grid(row=2,column=1,sticky="w",pady=6)
        self.bar=ttk.Progressbar(self,maximum=100)
        self.bar.grid(row=3,column=0,columnspan=2,sticky="ew",pady=(4,12))
        self.button=ttk.Button(self,text="Cancel",command=cancel)
        self.button.grid(row=4,column=0,columnspan=2,sticky="ew")
        self.place(relx=.5,rely=.47,anchor="center",width=640,height=310)
        self.lift()
        self.button.focus_set()
        self.after(50,self._grab)
        self.tests(0)
        self._spin()

    def _grab(self):
        try:self.grab_set()
        except tk.TclError:self.after(100,self._grab)

    def _spin(self):
        if self.state!="busy":return
        self.icon.delete("all")
        self.icon.create_oval(10,10,74,74,outline=self.app.bg,width=9)
        self.icon.create_arc(10,10,74,74,start=self.angle,extent=100,style="arc",outline=self.app.accent,width=9)
        self.angle=(self.angle-14)%360
        self.after(40,self._spin)

    def say(self,text):
        self.text.configure(text=text)

    def tests(self,good,of=5):
        self.dots.delete("all")
        for index in range(of):
            self.dots.create_oval(4+34*index,4,26+34*index,26,width=2,outline=self.app.accent,
                                  fill=self.app.accent if index<good else self.app.panel)

    def finish(self,good,title,text):
        self.state="good" if good else "bad"
        self.icon.delete("all")
        ink=self.app.accent if good else "#ff8d7a"
        self.icon.create_oval(10,10,74,74,outline=ink,width=6)
        lines=[(26,44,38,56,59,30)] if good else [(29,29,55,55),(55,29,29,55)]
        for points in lines:
            self.icon.create_line(*points,fill=ink,width=8,capstyle="round",joinstyle="round")
        if good:self.bar["value"]=100
        self.head.configure(text=title)
        self.say(text)
        self.button.configure(text="Close")

class PrintPetApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("PT35 Print Pet")
        self.geometry("800x480")
        self.minsize(640,400)
        # Match PT35's nfc_touch dark palette: mint accent and navy panels.
        self.bg="#101923"
        self.panel="#1d2c3a"
        self.ink="#f2f7fb"
        self.muted="#becfdf"
        self.accent="#76e8bb"
        self.configure(bg=self.bg)
        self._configure_style()
        self.uid=tk.StringVar(value=DEFAULT_UID)
        self.name=tk.StringVar(value="PT35")
        self.message=tk.StringVar(value="AWOO from PT35!")
        self.image_path=tk.StringVar()
        self.state=tk.StringVar(value="Ready — hold PT35 near Print Pet")
        self.report=tk.StringVar(value="Printer: unknown | Queue: — | Printed: —")
        self.link_label=tk.StringVar(value="NFC quality: not tested")
        self.link_quality=tk.IntVar(value=0)
        self.network=tk.StringVar(value="Print Pet's Wi-Fi: not read yet")
        self.ssid=tk.StringVar()
        self.security=tk.StringVar(value=SECURITY[0][1])
        self.wifi_user=tk.StringVar()
        self.wifi_password=tk.StringVar()
        self.wifi_server=tk.StringVar(value="radius.c3noc.net")
        self.show_password=tk.BooleanVar(value=False)
        self.guests=tk.BooleanVar(value=False)
        self.guests_known=False
        self.guests_changed=False
        self.searching=False
        self.box=None
        self.proc=None
        self.step=""
        self.hint=""
        self.cancelled=False
        self.filled=""
        self.last_line=""
        self.found={}
        self.events=queue.Queue()
        self.busy=False
        self.current=None
        self._photo=None
        self._build()
        self.after(100,self._poll)
        self.bind("<Escape>",lambda e:self._box_button() if self.box else self._close())
        self.bind("<Prior>",lambda e:self._switch_tab(-1))
        self.bind("<Next>",lambda e:self._switch_tab(1))
        self.bind("<Control-Tab>",lambda e:self._switch_tab(1))
        self.protocol("WM_DELETE_WINDOW",self._close)

    def _configure_style(self):
        style=ttk.Style(self)
        style.theme_use("clam")
        style.configure(".",font=("DejaVu Sans",13),
                        background=self.bg,foreground=self.ink)
        style.configure("TFrame",background=self.bg)
        style.configure("TLabel",background=self.bg,foreground=self.ink)
        style.configure("Muted.TLabel",foreground=self.muted)
        style.configure("TButton",background=self.panel,foreground=self.ink,
                        padding=(14,13),borderwidth=0,relief="flat",
                        font=("DejaVu Sans",12,"bold"))
        style.map("TButton",
                  background=[("pressed","#456076"),("active","#456076")],
                  foreground=[("disabled","#8295a8")])
        style.configure("Accent.TButton",background=self.accent,
                        foreground="#0c241c",padding=(14,14))
        style.map("Accent.TButton",
                  background=[("pressed","#a3f3d4"),("active","#a3f3d4")])
        style.configure("Small.TButton",padding=(10,8))
        for name in ("TCombobox","TCheckbutton"):
            style.configure(name,background=self.bg,foreground=self.ink,fieldbackground=self.panel,
                            arrowcolor=self.ink,insertcolor=self.ink,padding=(10,8))
        style.map("TCombobox",fieldbackground=[("readonly",self.panel)],foreground=[("readonly",self.ink)])
        style.map("TCheckbutton",background=[("active",self.bg)],indicatorcolor=[("selected",self.accent)])
        style.map("TEntry",fieldbackground=[("disabled",self.bg)],foreground=[("disabled","#5c6f82")])
        self.option_add("*TCombobox*Listbox.background",self.panel)
        self.option_add("*TCombobox*Listbox.foreground",self.ink)
        self.option_add("*TCombobox*Listbox.font",("DejaVu Sans",14))
        style.configure("TEntry",fieldbackground=self.panel,foreground=self.ink,
                        insertcolor=self.ink,padding=(10,9))
        style.configure("Horizontal.TProgressbar",troughcolor=self.panel,
                        background=self.accent,lightcolor=self.accent,
                        darkcolor=self.accent,borderwidth=0)
        style.configure("TNotebook",background=self.bg,borderwidth=0)
        style.configure("TNotebook.Tab",background=self.panel,foreground=self.ink,
                        padding=(17,11),font=("DejaVu Sans",12,"bold"))
        style.map("TNotebook.Tab",
                  background=[("selected",self.accent)],
                  foreground=[("selected","#0c241c")])

    def _switch_tab(self,direction):
        if self.box:return "break"
        tabs=self.tabs.tabs()
        current=self.tabs.index(self.tabs.select())
        self.tabs.select((current+direction)%len(tabs))
        return "break"

    def _build(self):
        notebook=ttk.Notebook(self)
        self.tabs=notebook
        notebook.pack(fill="both",expand=True,padx=10,pady=(8,0))
        status=ttk.Frame(notebook,padding=12)
        tickets=ttk.Frame(notebook,padding=12)
        pictures=ttk.Frame(notebook,padding=12)
        notebook.add(status,text="Status")
        notebook.add(tickets,text="Text receipt")
        setup=ttk.Frame(notebook,padding=(12,6))
        notebook.add(pictures,text="Picture")
        notebook.add(setup,text="Setup")
        self._build_setup(setup)
        notebook.bind("<<NotebookTabChanged>>",lambda e:self._search()
                      if notebook.select()==str(setup) and not self.found else None)
        for tab in (status,tickets,pictures):
            tab.columnconfigure(1,weight=1)

        ttk.Label(status,text="Print Pet NFC UID").grid(row=0,column=0,sticky="w",pady=5)
        ttk.Entry(status,textvariable=self.uid,width=25).grid(row=0,column=1,sticky="ew",pady=5)
        ttk.Label(status,textvariable=self.report,font=("DejaVu Sans",13)).grid(row=1,column=0,columnspan=2,sticky="w",pady=20)
        ttk.Button(status,text="Read NFC status",style="Accent.TButton",command=lambda:self._run("status")).grid(row=2,column=0,columnspan=2,sticky="ew",pady=6)
        ttk.Button(status,text="Pair owner key (arm via SSH first)",
                   command=lambda:self._run("pair")).grid(row=3,column=0,columnspan=2,sticky="ew",pady=6)
        ttk.Button(status,text="NFC link quality / positioning test (40 samples)",
                   command=lambda:self._run("linktest")).grid(
                       row=4,column=0,columnspan=2,sticky="ew",pady=6)
        ttk.Label(status,textvariable=self.link_label).grid(
            row=5,column=0,columnspan=2,sticky="w",pady=3)
        ttk.Progressbar(status,maximum=100,variable=self.link_quality).grid(
            row=6,column=0,columnspan=2,sticky="ew",pady=3)

        ttk.Label(tickets,text="Recipient / name").grid(row=0,column=0,sticky="w",pady=5)
        ttk.Entry(tickets,textvariable=self.name).grid(row=0,column=1,sticky="ew",pady=5)
        ttk.Label(tickets,text="Receipt message").grid(row=1,column=0,sticky="w",pady=5)
        ttk.Entry(tickets,textvariable=self.message).grid(row=1,column=1,sticky="ew",pady=5)
        ttk.Label(tickets,text="Paired owner NFC key — no display code needed").grid(
            row=2,column=0,columnspan=2,sticky="w",pady=5)
        ttk.Button(tickets,text="Print text over NFC",style="Accent.TButton",command=lambda:self._run("print")).grid(row=3,column=0,columnspan=2,sticky="ew",pady=12)

        ttk.Label(pictures,text="Photo / image").grid(row=0,column=0,sticky="w",pady=5)
        ttk.Entry(pictures,textvariable=self.image_path).grid(row=0,column=1,sticky="ew",pady=5)
        ttk.Button(pictures,text="Browse image…",command=self._choose_image).grid(row=1,column=0,columnspan=2,sticky="ew",pady=5)
        self.preview=ttk.Label(pictures,text="Choose a picture to preview it",anchor="center")
        self.preview.grid(row=2,column=0,columnspan=2,sticky="nsew",pady=8)
        pictures.rowconfigure(2,weight=1)
        ttk.Label(pictures,text="NFC sends a small 160×120 monochrome PNG in chunks.").grid(row=3,column=0,columnspan=2,sticky="w")
        ttk.Button(pictures,text="Print picture over NFC",style="Accent.TButton",command=lambda:self._run("image")).grid(row=4,column=0,columnspan=2,sticky="ew",pady=7)

        footer=ttk.Frame(self,padding=(10,5))
        footer.pack(fill="x")
        ttk.Label(footer,textvariable=self.state,style="Muted.TLabel",wraplength=660).pack(side="left",fill="x",expand=True)
        ttk.Button(footer,text="Close",command=self._close).pack(side="right")
        log_frame=ttk.Frame(self,padding=(10,0,10,8))
        log_frame.pack(fill="x")
        self.log=tk.Text(log_frame,height=3,wrap="word",font=("DejaVu Sans Mono",10),
                         bg=self.panel,fg=self.ink,insertbackground=self.ink,
                         relief="flat",borderwidth=0,padx=8,pady=5)
        self.log.pack(fill="x")
        self.log.configure(state="disabled")

    def _build_setup(self,page):
        """Wi-Fi of the station. Works without any network, only over NFC."""
        page.columnconfigure(1,weight=1)
        page.columnconfigure(3,weight=1)
        def row(number,label,widget,column=0,span=1):
            ttk.Label(page,text=label).grid(row=number,column=column,sticky="w",padx=(0,8),pady=3)
            widget.grid(row=number,column=column+1,columnspan=span,sticky="ew",padx=(0,8),pady=3)
        ttk.Label(page,textvariable=self.network,style="Muted.TLabel",wraplength=560).grid(
            row=0,column=0,columnspan=4,sticky="w",pady=3)
        ttk.Button(page,text="Read",style="Small.TButton",
                   command=lambda:self._setup("Read Print Pet's Wi-Fi",{"do":"info"})).grid(row=0,column=4,sticky="ew",pady=3)
        self.ssid_box=ttk.Combobox(page,textvariable=self.ssid)
        self.ssid_box.bind("<<ComboboxSelected>>",self._network_chosen)
        row(1,"Wi-Fi name",self.ssid_box,span=3)
        ttk.Button(page,text="Search",style="Small.TButton",
                   command=lambda:self._search(True)).grid(row=1,column=4,sticky="ew",pady=3)
        kind=ttk.Combobox(page,textvariable=self.security,state="readonly",values=[label for _,label in SECURITY])
        kind.bind("<<ComboboxSelected>>",lambda e:self._security_changed())
        row(2,"Security",kind,span=3)
        self.password_entry=ttk.Entry(page,textvariable=self.wifi_password,show="•")
        row(3,"Password",self.password_entry,span=3)
        ttk.Checkbutton(page,text="Show",variable=self.show_password,command=lambda:self.password_entry.configure(
            show="" if self.show_password.get() else "•")).grid(row=3,column=4,sticky="w",pady=3)
        self.user_entry=ttk.Entry(page,textvariable=self.wifi_user,width=12)
        row(4,"User",self.user_entry)
        self.server_entry=ttk.Entry(page,textvariable=self.wifi_server,width=18)
        row(4,"Server",self.server_entry,column=2)
        ttk.Button(page,text="Connect Print Pet to this Wi-Fi",style="Accent.TButton",
                   command=self._connect).grid(row=5,column=0,columnspan=5,sticky="ew",pady=(6,0))
        ttk.Checkbutton(page,text="Let people on this Wi-Fi print, with the code from the display",
                        variable=self.guests,command=self._guests_clicked).grid(
                            row=6,column=0,columnspan=4,sticky="w",pady=(8,0))
        ttk.Button(page,text="Send",style="Small.TButton",command=lambda:self._setup(
            "Guest printing "+("on" if self.guests.get() else "off"),self._guest_wish())).grid(
                row=6,column=4,sticky="ew",pady=(8,0))
        self._security_changed()

    def _guests_clicked(self):
        self.guests_changed=True        # goes along with the next Connect, or alone with Send

    def _guest_wish(self):
        return {"do":"guests","on":self.guests.get()}

    def _search(self,unfold=False):
        """With the PT35's own Wi-Fi: no tag, and nothing on the air to the Print Pet."""
        if self.searching:return
        self.searching=True
        self.state.set("PT35 is searching for Wi-Fi…")
        def work():
            try:self.events.put(("networks",pt35_wifi.networks(),unfold))
            except Exception as exc:self.events.put(("networks",str(exc) or "no answer",unfold))
        threading.Thread(target=work,daemon=True).start()

    def _networks_found(self,networks,unfold):
        self.searching=False
        if isinstance(networks,str):
            self.state.set("PT35 cannot search ("+networks[:70]+"). Type the name instead.")
            return
        self.found={ssid:kind for ssid,_,kind in networks}
        self.ssid_box.configure(values=list(self.found))
        self.state.set(f"PT35 found {len(self.found)} Wi-Fi. Choose one from the list."
                       if self.found else "PT35 found no Wi-Fi")
        if unfold and self.found and not self.box:
            self.tk.call("ttk::combobox::Post",self.ssid_box)

    def _kind(self):
        return next(kind for kind,label in SECURITY if label==self.security.get())

    def _security_changed(self):
        kind=self._kind()
        self.password_entry.configure(state="disabled" if kind=="open" else "normal")
        for entry in (self.user_entry,self.server_entry):
            entry.configure(state="normal" if kind=="enterprise" else "disabled")

    def _network_chosen(self,_event=None):
        ssid=self.ssid.get()
        kind=self.found.get(ssid)
        if not kind:return
        self.security.set(dict(SECURITY)[kind])
        self._security_changed()
        # On the congress any user and password will do; its own name is the custom.
        guess=ssid if kind=="enterprise" and re.fullmatch(r"\d\dC3",ssid) else ""
        self.wifi_user.set(guess)
        self.wifi_password.set(guess)
        self.filled=guess
        self.state.set("Chosen: "+ssid)
        def work():
            try:self.events.put(("saved",ssid,pt35_wifi.saved(ssid,kind)))
            except Exception:pass       # then it has to be typed
        threading.Thread(target=work,daemon=True).start()

    def _saved_found(self,ssid,known):
        if self.ssid.get()!=ssid or self.wifi_password.get()!=self.filled or not known.get("password"):
            return
        self.wifi_password.set(known["password"])
        if known.get("user"):self.wifi_user.set(known["user"])
        if known.get("server"):self.wifi_server.set(known["server"])
        self.state.set("Password filled in: this PT35 knows the Wi-Fi")

    def _connect(self):
        kind=self._kind()
        # No strip(): a password or a network name may really end in a space.
        wish={"do":"wifi","ssid":self.ssid.get(),"kind":kind}
        if not wish["ssid"]:
            messagebox.showerror("Wi-Fi","Choose or type the name of the Wi-Fi first",parent=self)
            return
        if kind!="open":
            wish["password"]=self.wifi_password.get()
        if kind=="password" and not 8<=len(wish["password"].encode("utf-8"))<=63:
            messagebox.showerror("Wi-Fi","A Wi-Fi password has 8 to 63 characters",parent=self)
            return
        if kind=="enterprise":
            wish.update(user=self.wifi_user.get(),server=self.wifi_server.get().strip())
            if not (wish["user"] and wish["password"] and wish["server"]):
                messagebox.showerror("Wi-Fi","This Wi-Fi needs user, password and server",parent=self)
                return
        # The guest switch first: afterwards the PT35 may leave the tag.
        self._setup(f"Connect to “{wish['ssid']}”",*([self._guest_wish()] if self.guests_changed else []),wish)

    def _setup(self,title,*wishes):
        if self.busy or self.box:return
        self.step=""
        self.last_line=""
        self.result=None
        self._run("setup",json.dumps(wishes)+"\n")
        if self.busy:
            self.box=LinkBox(self,title,self._box_button)
            self.box.say("Starting the NFC reader…")

    def _box_button(self):
        """Cancel while it runs, Close afterwards."""
        if self.box.state=="busy":
            self.cancelled=True
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
            text={"":"Nothing was sent.","search":"Nothing was sent.","test":"Nothing was sent.",
                  "wait":"Print Pet has the settings and carries on by itself. Press Read to see the result."}.get(
                      self.step,"Stopped while sending. Press Read to see what Print Pet has now.")
            self.box.finish(self.step=="wait","Sent" if self.step=="wait" else "Cancelled",text)
            return
        self.box.grab_release()
        self.box.destroy()
        self.box=None

    def _box_done(self,code):
        """The helper has ended."""
        if not self.box or self.box.state!="busy":return
        answer=self.result or {}
        if code==0 and answer and "error" not in answer:
            if answer.get("connected"):
                text=(answer.get("ssid") or "")+"\nAddress: "+(answer.get("ip") or "none")
                self.box.finish(True,"Print Pet is connected",text)
            elif answer.get("job",{}).get("name")=="wifi" and answer["job"]["state"]!="done":
                # Read after leaving the tag early: how did the last Connect end?
                running=answer["job"]["state"]=="running"
                self.box.finish(running,"Print Pet is still connecting" if running else "Could not connect",
                                "Press Read again in a moment." if running else answer["job"].get("why",""))
            elif "ip" in answer:
                self.box.finish(True,"Print Pet's Wi-Fi",(answer.get("ssid") or "not connected")
                                +"\nAddress: "+(answer["ip"] or "none"))
            else:
                self.box.finish(True,"Done",self.state.get())
        else:
            self.box.finish(False,"That did not work",
                            answer.get("error") or self.last_line.split("error: ")[-1][:200] or "NFC error, see log")

    def _setup_step(self,answer):
        box=self.box if self.box and self.box.state=="busy" else None
        if "contact" in answer:
            if box:box.say(self.hint if answer["contact"] else "Contact lost. Hold the PT35 on the tag again, it carries on.")
            return
        step=self.step=answer["step"]
        self.hint={"search":"Contact lost, searching again…\nHold the PT35 on the Print Pet's tag." if answer.get("lost")
                       else "Searching for Print Pet…\nHold the PT35 on its tag.",
                   "test":"Found it. Testing the connection, hold still…",
                   "send":"Connection is good. Sending, hold still…",
                   "wait":"Print Pet has the settings and is connecting now.\n"
                       "Stay on the tag to see the result, or press Close."}[step]
        self.state.set(self.hint.splitlines()[0])
        if not box:return
        box.say(self.hint)
        if step=="search":box.tests(0)
        if step=="test":box.tests(answer["good"],answer["of"])
        if step=="send":box.bar["value"]=100*answer["done"]/answer["of"]
        if step=="wait":box.button.configure(text="Close")

    def _setup_answer(self,answer):
        if "step" in answer or "contact" in answer:
            self._setup_step(answer)
            return
        self.result=answer
        if "error" in answer:
            self.state.set(answer["error"])
            return
        if "guests" in answer:
            self.guests_known=bool(answer["guests"])
            self.guests_changed=False
            self.guests.set(self.guests_known)
            self.state.set("People on this Wi-Fi may print with the code" if self.guests_known
                           else "Guest printing is off")
        if "ip" in answer:
            self.network.set("Print Pet's Wi-Fi: "+(answer.get("ssid") or "none")
                             +"  ·  "+(answer["ip"] or "no address"))
            self.state.set("Connected" if answer.get("connected") else "Network read")
        if answer.get("connected"):
            self.wifi_password.set("")

    def _choose_image(self):
        file=filedialog.askopenfilename(parent=self,
            filetypes=[("Images","*.png *.jpg *.jpeg *.bmp *.webp"),("All files","*")])
        if not file:return
        self.image_path.set(file)
        try:
            with Image.open(file) as im:
                im=ImageOps.exif_transpose(im)
                im.thumbnail((320,100))
                self._photo=ImageTk.PhotoImage(im.convert("RGB"))
            self.preview.configure(image=self._photo,text="")
        except (OSError,ValueError) as exc:
            self.preview.configure(image="",text=str(exc))

    def _append(self,line):
        self.log.configure(state="normal")
        self.log.insert("end",line.rstrip()+"\n")
        self.log.see("end")
        if int(self.log.index("end-1c").split(".")[0])>150:
            self.log.delete("1.0","51.0")
        self.log.configure(state="disabled")

    def _run(self,action,stdin=None):
        if self.busy:return
        uid=self.uid.get().strip().upper()
        if not UID_RE.fullmatch(uid):
            messagebox.showerror("Invalid UID","Expected 16 hex digits for the external Print Pet tag",parent=self)
            return
        cmd=[sys.executable,"-u",str(CLI),action,"--uid",uid]
        if action=="pair":
            if not messagebox.askyesno("One-time NFC owner pairing",
                "Arm pairing on Print Pet over SSH first:\n"
                "python3 ~/print-pet/print_station/nfc_pairing.py arm\n\n"
                "Then keep PT35 aligned with the tag for BOTH pairing steps.\n"
                "This will replace any previous PT35 owner key.",parent=self):
                return
            cmd.append("--confirm")
        if action in ("print","image"):
            if action=="print":
                name=self.name.get().strip()
                msg=self.message.get().strip()
                if not name or not msg or len(name)>40 or len(msg)>40 or not(name+msg).isascii():
                    messagebox.showerror("Text receipt","Use short ASCII fields (1–40 characters)",parent=self)
                    return
                try:
                    pack("print","00000000",name=name,message=msg,a="0"*16)
                except ValueError as exc:
                    messagebox.showerror("NFC receipt limit",str(exc)+"; use a shorter message.",parent=self)
                    return
                cmd.extend(["--name",name,"--message",msg])
            else:
                photo=Path(self.image_path.get()).expanduser()
                if not photo.is_file():
                    messagebox.showerror("Picture","Choose an existing image file first",parent=self)
                    return
                cmd.extend(["--image",str(photo)])
            if not messagebox.askyesno("Confirm NFC print",
                "Send this print job to Print Pet over NFC?\nKeep the antennas aligned until acknowledged.",parent=self):
                return
            cmd.append("--confirm")
        self.busy=True
        self.proc=None
        self.cancelled=False
        self.action=action
        self.state.set("Communicating over NFC…")
        def work():
            try:
                proc=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                                      stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                                      text=True,encoding="utf-8",bufsize=1)
                self.proc=proc
                if self.cancelled:proc.terminate()
                if stdin:
                    proc.stdin.write(stdin)
                    proc.stdin.close()
                lines=[]
                for line in proc.stdout:
                    lines.append(line)
                    self.events.put(("line",line))
                rc=proc.wait()
                self.events.put(("exit",rc))
            except OSError as exc:
                self.events.put(("line",str(exc)))
                self.events.put(("exit",-1))
        threading.Thread(target=work,daemon=True).start()

    def _poll(self):
        try:
            while True:
                event=self.events.get_nowait()
                if event[0]=="line":
                    line=event[1]
                    if line.startswith("SETUP "):
                        try:self._setup_answer(json.loads(line[6:]))
                        except (ValueError,TypeError,KeyError):self._append(line)
                    elif line.strip():
                        self.last_line=line.strip()
                        self._append(line)
                    if line.startswith("Image NFC "):
                        self.state.set(line.strip())
                    if line.startswith("LINK "):
                        match=re.search(r"quality10=([0-9]+)%",line)
                        if match:
                            self.link_quality.set(int(match.group(1)))
                            self.link_label.set("Recent NFC success: "+match.group(1)+"%")
                        self.state.set(line.strip()[:145])
                    if line.startswith("SUMMARY "):
                        match=re.search(r"rate=([0-9.]+)%",line)
                        if match:
                            self.link_label.set("NFC test finished: "+match.group(1)+"% overall")
                        self.state.set(line.strip()[:145])
                    if line.startswith("Print Pet:"):
                        try:
                            import ast
                            status=ast.literal_eval(line.split("Print Pet:",1)[1].strip())
                            if isinstance(status,dict):
                                if "ready" in status:
                                    self.report.set("Printer: "+("ready" if status.get("ready") else "offline")
                                                    +" | Printing: "+str(bool(status.get("printing")))
                                                    +" | Queue: "+str(status.get("queue","—"))
                                                    +" | Printed: "+str(status.get("printed","—")))
                                elif status.get("ok"):
                                    message=str(status.get("message","Accepted by Print Pet"))
                                    self.state.set("Paired — owner NFC ready" if "paired" in message.lower() else message)
                        except (ValueError,SyntaxError):pass
                elif event[0]=="networks":
                    self._networks_found(*event[1:])
                elif event[0]=="saved":
                    self._saved_found(*event[1:])
                elif event[0]=="exit":
                    self.busy=False
                    if self.action=="setup":
                        self._box_done(event[1])
                        if self.state.get()=="Communicating over NFC…":
                            self.state.set("NFC error — see log")
                    elif event[1]:
                        self.state.set("NFC error — see log")
                    elif not (self.state.get().startswith("Image queued") or self.state.get().startswith("Paired")):
                        self.state.set("Completed")
        except queue.Empty:
            pass
        self.after(100,self._poll)

    def _close(self):
        if self.busy:
            messagebox.showinfo("NFC transfer active",
                                "An NFC exchange is in progress. Finish it before closing.",parent=self)
            return
        self.destroy()

if __name__=="__main__":
    PrintPetApp().mainloop()
