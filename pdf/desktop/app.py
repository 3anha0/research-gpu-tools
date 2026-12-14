"""Windows PDF解析助手。"""
import argparse
import json
import os
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinterdnd2 import COPY, DND_FILES, TkinterDnD
from client_backend import export_result
from network import Api
from service_control import stop_shared_services, start_shared_services, shared_service_status
from ssh_login import SshSession, login_defaults, update_login_settings, connection_error_message


class PdfApp:
    def __init__(self, config_dir=None, visible=True, check_service=True, defaults=None):
        self.defaults = defaults or {}
        base = Path(config_dir) if config_dir else Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'ResearchGpuTools' / 'PdfParser'
        self.settings_path = base / 'settings.json'
        self.settings = dict(self.defaults)
        self.settings['manage_shared_service_on_close'] = False
        self.settings['output'] = str(Path.home() / 'Downloads/PDF解析结果')
        try:
            self.settings.update(json.loads(self.settings_path.read_text(encoding='utf-8')))
        except (OSError, ValueError):
            pass
        self.root = TkinterDnD.Tk()
        if not visible:
            self.root.withdraw()
        self.root.title('PDF解析助手')
        self.root.geometry('860x650')
        self.root.minsize(720, 540)
        self.root.configure(bg='#f2f5f9')
        self.rows = {}
        self.events = queue.Queue()
        self.busy = False
        self.closing = threading.Event()
        self.shutting_down = False
        self._destroyed = False
        self.service_pending = False
        self.service_state = 'unknown'
        self.close_after_service = False
        self.batch_cancel = threading.Event()
        self.connection_revision = 0
        self.ssh_session = SshSession()
        self.login_pending = False
        self.login_window = None
        self.output = tk.StringVar(value=self.settings['output'])
        self.status = tk.StringVar(value='添加PDF后，选择保存位置并开始解析')
        self.connection = tk.StringVar(value='未登录 · 使用服务器 SSH 账号连接')
        self.make_widgets()
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self.root.after(100, self.drain)
        self.service_controls()
        if check_service:
            self.root.after(150, self.service_settings)

    def make_widgets(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('.', font=('Microsoft YaHei UI', 10))
        style.configure('TFrame', background='#f2f5f9')
        style.configure('TLabel', background='#f2f5f9', foreground='#172b43')
        style.configure('TButton', padding=(13, 7))
        style.configure('Primary.TButton', background='#2364cf', foreground='white')
        style.map('Primary.TButton', background=[('active', '#164da7'), ('disabled', '#a5b9d5')])
        style.configure('Treeview', rowheight=34, background='white', fieldbackground='white', borderwidth=0)
        style.configure('Treeview.Heading', font=('Microsoft YaHei UI', 10, 'bold'), padding=8)
        outer = ttk.Frame(self.root, padding=24)
        outer.pack(fill='both', expand=True)
        # 优先给底部操作区留出空间，文件列表只使用剩余高度。
        footer = ttk.Frame(outer)
        footer.pack(side='bottom', fill='x', pady=(14, 0))
        self.progress = ttk.Progressbar(footer, mode='indeterminate')
        self.progress.pack(fill='x', pady=(0, 8))
        ttk.Label(footer, textvariable=self.status, foreground='#63758a', wraplength=760).pack(anchor='w')
        bottom = ttk.Frame(footer)
        bottom.pack(fill='x', pady=(16, 0))
        self.start_button = ttk.Button(bottom, text='开始解析', style='Primary.TButton', command=self.start)
        self.start_button.pack(side='right')
        ttk.Button(bottom, text='打开结果目录', command=self.open_result).pack(side='right', padx=10)
        ttk.Label(bottom, text='解析完成后，可将正文交给AI翻译', foreground='#63758a').pack(side='left')
        header = ttk.Frame(outer)
        header.pack(fill='x')
        ttk.Label(header, text='PDF 解析助手', font=('Microsoft YaHei UI', 22, 'bold')).pack(side='left')
        self.settings_button = ttk.Button(header, text='登录 / 连接设置', command=self.service_settings)
        self.settings_button.pack(side='right')
        ttk.Label(outer, textvariable=self.connection, foreground='#63758a').pack(anchor='w', pady=(3, 17))
        self.service_panel = ttk.Frame(outer, padding=(10, 6))
        self.service_enabled = tk.BooleanVar(value=False)
        self.service_text = tk.StringVar(value='状态未检查，打开开关可启动服务')
        service_line = ttk.Frame(self.service_panel)
        service_line.pack(fill='x')
        self.service_switch = ttk.Checkbutton(service_line, text='共享解析服务', variable=self.service_enabled,
                                              command=self.toggle_service)
        self.service_switch.pack(side='left')
        self.service_refresh = ttk.Button(service_line, text='刷新状态', command=self.refresh_service_status)
        self.service_refresh.pack(side='right')
        ttk.Label(self.service_panel, textvariable=self.service_text, wraplength=620).pack(anchor='w', pady=(4, 0))
        ttk.Label(self.service_panel, text='关闭会停止所有人的 PDF 解析；已完成结果保留。关闭本窗口也会停止服务。',
                  foreground='#925321', wraplength=620).pack(anchor='w')
        if self.settings.get('manage_shared_service_on_close', False):
            self.service_panel.pack(fill='x', pady=(0, 10))
        self.drop = tk.Canvas(outer, height=105, bg='#eaf1ff', highlightthickness=1, highlightbackground='#b0c7ef', cursor='hand2')
        self.drop.pack(fill='x')
        self.drop.bind('<Configure>', self.paint_drop)
        self.drop.bind('<Button-1>', lambda event: self.choose_files())
        self.drop.drop_target_register(DND_FILES)
        self.drop.dnd_bind('<<Drop>>', self.on_drop)
        actions = ttk.Frame(outer)
        actions.pack(fill='x', pady=(12, 16))
        self.add_button = ttk.Button(actions, text='选择 PDF…', command=self.choose_files)
        self.add_button.pack(side='left')
        self.clear_button = ttk.Button(actions, text='清空列表', command=self.clear)
        self.clear_button.pack(side='left', padx=8)
        ttk.Label(actions, text='支持多篇文件 · 每篇单独保存', foreground='#63758a').pack(side='right')
        location = ttk.Frame(outer)
        location.pack(fill='x', pady=(0, 16))
        ttk.Label(location, text='保存到').pack(side='left', padx=(0, 12))
        self.output_entry = ttk.Entry(location, textvariable=self.output)
        self.output_entry.pack(side='left', fill='x', expand=True, ipady=5)
        self.output_button = ttk.Button(location, text='选择目录…', command=self.choose_output)
        self.output_button.pack(side='right', padx=(9, 0))
        table = ttk.Frame(outer)
        table.pack(fill='both', expand=True)
        self.tree = ttk.Treeview(table, columns=('file', 'state'), show='headings', selectmode='extended')
        self.tree.heading('file', text='PDF 文件')
        self.tree.heading('state', text='处理状态')
        self.tree.column('file', width=480, minwidth=250)
        self.tree.column('state', width=235, minwidth=180)
        self.tree.pack(side='left', fill='both', expand=True)
        scrollbar = ttk.Scrollbar(table, orient='vertical', command=self.tree.yview)
        scrollbar.pack(side='right', fill='y')
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.drop_target_register(DND_FILES)
        self.tree.dnd_bind('<<Drop>>', self.on_drop)
        self.tree.bind('<Double-1>', lambda event: self.open_result())
        self.root.drop_target_register(DND_FILES)
        self.root.dnd_bind('<<Drop>>', self.on_drop)

    def paint_drop(self, event):
        self.drop.delete('all')
        self.drop.create_text(event.width/2, 36, text='将 PDF 拖到这里', fill='#2256a1', font=('Microsoft YaHei UI', 15, 'bold'))
        self.drop.create_text(event.width/2, 73, text='或点击选择文件，无需安装模型', fill='#63758a', font=('Microsoft YaHei UI', 10))

    def on_drop(self, event):
        self.add_files(self.root.tk.splitlist(event.data))
        return COPY

    def add_files(self, paths):
        seen = {str(row['path']).casefold() for row in self.rows.values()}
        invalid = 0
        for value in paths:
            path = Path(value).resolve()
            if path.suffix.lower() != '.pdf' or not path.is_file():
                invalid += 1
                continue
            if str(path).casefold() in seen:
                continue
            iid = self.tree.insert('', 'end', values=(path.name, '待提交'))
            self.rows[iid] = {'path': path, 'output': None, 'state': 'pending'}
            seen.add(str(path).casefold())
        if invalid:
            self.status.set('已忽略{}个非PDF文件或无效路径'.format(invalid))
        elif not self.busy:
            self.status.set('已添加{}篇PDF，请选择保存位置并开始解析'.format(len(self.rows)))

    def choose_files(self):
        self.add_files(filedialog.askopenfilenames(parent=self.root, title='选择PDF', filetypes=[('PDF文件', '*.pdf'), ('所有文件', '*.*')]))

    def save_settings(self):
        self.settings['output'] = self.output.get().strip()
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings_path.write_text(json.dumps(self.settings, ensure_ascii=False, indent=2), encoding='utf-8')

    def set_output(self, path):
        self.output.set(str(path))
        self.save_settings()

    def choose_output(self):
        path = filedialog.askdirectory(parent=self.root, title='选择保存结果的文件夹', initialdir=self.output.get() if Path(self.output.get()).is_dir() else str(Path.home()))
        if path:
            self.set_output(path)

    def clear(self):
        if not self.busy:
            for iid in list(self.rows):
                self.tree.delete(iid)
            self.rows.clear()
            self.status.set('拖入PDF开始使用')

    def check_connection(self):
        revision = self.connection_revision
        try:
            api = self.ssh_session.api()
            health = api.health()
            # 新进程启动后可能尚未发送第一次心跳，短暂等待，避免界面永久停在“未就绪”。
            for _ in range(5):
                if health['worker_ready'] or self.service_state != 'on' or revision != self.connection_revision:
                    break
                if self.closing.wait(1):
                    return
                health = api.health()
            text = 'SSH 服务已连接' if health['worker_ready'] else 'SSH 已连接 · GPU节点暂未就绪，任务将排队'
        except Exception as error:
            text = str(error)
        self.events.put(('connection', text, revision))

    def refresh_service_panel(self):
        if self.settings.get('manage_shared_service_on_close', False):
            self.service_panel.pack(fill='x', pady=(0, 10), before=self.drop)
            self.refresh_service_status()
        else:
            self.service_panel.pack_forget()
            self.service_controls()

    def service_controls(self):
        disabled = self.service_pending or self.shutting_down or self.close_after_service or getattr(self, 'login_pending', False)
        for widget in (self.service_switch, self.service_refresh):
            widget.configure(state='disabled' if disabled else 'normal')
        self.settings_button.configure(state='disabled' if disabled or self.busy else 'normal')
        connected = bool(getattr(self, 'ssh_session', None) and self.ssh_session.is_connected)
        blocked = self.busy or disabled or not connected or (self.settings.get('manage_shared_service_on_close', False) and self.service_state != 'on')
        self.start_button.configure(state='disabled' if blocked else 'normal')

    def refresh_service_status(self):
        self.begin_service_action('check')

    def toggle_service(self):
        if self.service_pending or self.shutting_down:
            return
        enabled = self.service_enabled.get()
        if not enabled:
            if not messagebox.askyesno('关闭共享解析服务',
                    '这会停止共享入口和 GPU worker，其他客户端也将暂时无法使用。\n正在解析的任务会中断，已完成结果保留。\n确定关闭服务？', parent=self.root):
                self.service_enabled.set(True)
                return
            self.batch_cancel.set()
        self.begin_service_action('start' if enabled else 'stop')

    def begin_service_action(self, action):
        if (not self.settings.get('manage_shared_service_on_close', False)
                or self.service_pending or self.shutting_down or self._destroyed or getattr(self, 'login_pending', False)):
            return
        self.service_pending = True
        self.connection_revision += 1
        self.service_text.set({'start': '正在启动内网入口和 GPU worker…',
                               'stop': '正在停止 GPU worker 和内网入口…',
                               'check': '正在核验两端服务状态…'}[action])
        self.service_controls()
        threading.Thread(target=self.run_service_action, args=(action,), daemon=False).start()

    def run_service_action(self, action):
        error = None
        states = None
        try:
            if action == 'start':
                start_shared_services()
            elif action == 'stop':
                stop_shared_services()
        except Exception as failure:
            error = str(failure)
        try:
            states = shared_service_status()
        except Exception as failure:
            error = (error+'\n' if error else '')+str(failure)
        self.events.put(('service_result', action, states, error))

    def service_settings(self):
        if self.busy or self.service_pending or self.closing.is_set():
            return
        if self.login_window is not None:
            self.login_window.lift()
            return
        window = tk.Toplevel(self.root)
        self.login_window = window
        window.title('登录 SSH 服务器')
        window.resizable(False, False)
        panel = ttk.Frame(window, padding=20)
        panel.pack(fill='both', expand=True)
        try:
            saved = login_defaults(self.settings)
        except ValueError:
            saved = login_defaults({})
        host = tk.StringVar(value=saved['host'])
        port = tk.StringVar(value=str(saved['port']))
        username = tk.StringVar(value=saved['username'])
        password = tk.StringVar(value=saved['password'])
        remember = tk.BooleanVar(value=saved['remember'])
        self.login_password = password
        self.login_message = tk.StringVar(value='使用现有服务器账号登录，连接会自动建立。')
        manage = tk.BooleanVar(value=self.settings.get('manage_shared_service_on_close', False))
        self.login_inputs = []
        for row, (label, value) in enumerate((('SSH 服务器', host), ('端口', port),
                                             ('用户名', username), ('密码', password))):
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky='w', pady=7)
            entry = ttk.Entry(panel, textvariable=value, width=38, show='•' if row == 3 else '')
            entry.grid(row=row, column=1, padx=(12, 0), sticky='ew')
            self.login_inputs.append(entry)
        remember_button = ttk.Checkbutton(panel, text='记住密码（仅此 Windows 用户可读取）', variable=remember)
        remember_button.grid(row=4, column=0, columnspan=2, sticky='w', pady=(10, 5))
        self.login_inputs.append(remember_button)
        # 只有已保存维护偏好的这台电脑保留管理选项，普通登录不增加全局停机功能。
        if self.settings.get('manage_shared_service_on_close', False):
            control = ttk.Checkbutton(panel, text='保留本机维护模式：关闭窗口时停止共享服务', variable=manage)
            control.grid(row=5, column=0, columnspan=2, sticky='w', pady=(6, 4))
            self.login_inputs.append(control)
            ttk.Label(panel, text='维护开关沿用本机 SSH 身份；停止服务会影响所有客户端。',
                      wraplength=430, foreground='#925321').grid(row=6, column=0, columnspan=2, sticky='w')
        ttk.Label(panel, textvariable=self.login_message, wraplength=430, foreground='#63758a').grid(
            row=7, column=0, columnspan=2, sticky='w', pady=(12, 4))
        buttons = ttk.Frame(panel)
        buttons.grid(row=8, column=0, columnspan=2, sticky='e', pady=(12, 0))
        ttk.Button(buttons, text='断开本机连接', command=self.disconnect_login).pack(side='left', padx=(0, 8))
        def login():
            self.settings['manage_shared_service_on_close'] = manage.get()
            self.begin_login(host.get(), port.get(), username.get(), password.get(), remember.get())
        self.login_button = ttk.Button(buttons, text='登录并连接', style='Primary.TButton', command=login)
        self.login_button.pack(side='left')
        window.bind('<Return>', lambda event: login() if not self.login_pending else None)
        def close_dialog():
            if self.login_pending:
                self.disconnect_login()
            password.set('')
            self.login_window = None
            window.destroy()
        window.protocol('WM_DELETE_WINDOW', close_dialog)
        window.transient(self.root)
        window.grab_set()
        self.login_inputs[3 if not saved['password'] else 0].focus_set()

    def _login_controls(self):
        if getattr(self, 'login_window', None) is not None:
            disabled = self.login_pending or self.closing.is_set() or self.shutting_down
            for widget in self.login_inputs + [self.login_button]:
                widget.configure(state='disabled' if disabled else 'normal')

    def begin_login(self, host, port, username, password, remember):
        if self.busy or self.service_pending or self.login_pending or self.closing.is_set():
            return False
        try:
            if not password:
                raise ValueError('请输入 SSH 密码。')
            update_login_settings(self.settings, host, port, username, password, remember)
            self.save_settings()
        except (ValueError, RuntimeError, OSError) as error:
            messagebox.showerror('无法登录', str(error), parent=self.login_window or self.root)
            return False
        self.connection_revision += 1
        revision = self.connection_revision
        self.ssh_session.close()
        self.ssh_session = SshSession()
        session = self.ssh_session
        self.login_pending = True
        self.connection.set('正在连接 SSH 服务器…')
        if self.login_window is not None:
            self.login_message.set('正在验证账号并连接解析服务，请稍候…')
        self.service_controls()
        self._login_controls()
        threading.Thread(target=self.run_login, args=(host, port, username, password,
                         self.settings['ssh_client_id'], revision, session), daemon=True).start()
        return True

    def run_login(self, host, port, username, password, client_id, revision, session):
        error = None
        text = ''
        try:
            session.connect(host, port, username, password, client_id)
            health = session.api().health()
            text = 'SSH 服务已连接' if health['worker_ready'] else 'SSH 已连接 · GPU节点暂未就绪，任务将排队'
        except Exception as failure:
            error = connection_error_message(failure)
        self.events.put(('login_result', revision, error, text))

    def close_login_connection(self):
        self.connection_revision = getattr(self, 'connection_revision', 0) + 1
        self.login_pending = False
        session = getattr(self, 'ssh_session', None)
        if session:
            session.close()
        self._login_controls()

    def disconnect_login(self):
        if self.busy or self.service_pending or self.closing.is_set():
            return
        self.close_login_connection()
        self.login_pending = False
        self.connection.set('已断开本机连接 · 可重新登录')
        if self.login_window is not None:
            self.login_message.set('本机连接已断开，服务器上的服务保持原状。')
        self.service_controls()
        self._login_controls()

    def start(self):
        if self.closing.is_set() or self.busy:
            return
        if not self.ssh_session.is_connected:
            self.service_settings()
            return
        if self.settings.get('manage_shared_service_on_close', False) and (self.service_pending or self.service_state != 'on'):
            messagebox.showinfo('服务尚未就绪', '请先打开“共享解析服务”开关，等待入口和 GPU worker 启动。', parent=self.root)
            return
        pending = [(iid, row['path']) for iid, row in self.rows.items() if row['state'] != 'completed']
        if self.busy:
            return
        if not pending:
            messagebox.showinfo('添加PDF', '请先拖入或选择PDF文件', parent=self.root)
            return
        if not self.output.get().strip():
            self.choose_output()
            return
        try:
            output = Path(self.output.get()).expanduser().resolve()
            output.mkdir(parents=True, exist_ok=True)
            self.save_settings()
            api = self.ssh_session.api()
        except Exception as error:
            messagebox.showerror('无法开始', str(error), parent=self.root)
            return
        self.busy = True
        self.batch_cancel.clear()
        for widget in (self.start_button, self.clear_button, self.settings_button, self.output_button, self.output_entry):
            widget.configure(state='disabled')
        self.progress.start(12)
        self.status.set('正在提交，本批共{}篇PDF'.format(len(pending)))
        threading.Thread(target=self.run_batch, args=(api, pending, output, self.batch_cancel), daemon=True).start()

    def run_batch(self, api, pending, output, cancel=None):
        cancel = cancel or self.closing
        waiting = {}
        failures = 0
        try:
            for iid, path in pending:
                if self.closing.is_set() or cancel.is_set():
                    return
                self.events.put(('row', iid, '正在上传', None))
                try:
                    job = api.submit(path)
                    waiting[iid] = {'job': job, 'path': path, 'errors': 0}
                except Exception as error:
                    failures += 1
                    self.events.put(('error', iid, str(error)))
            while waiting and not self.closing.is_set() and not cancel.is_set():
                for iid, item in list(waiting.items()):
                    if self.closing.is_set() or cancel.is_set():
                        return
                    try:
                        job = api.status(item['job']['id'])
                        if job['state'] == 'completed':
                            self.events.put(('row', iid, '正在下载和保存', None))
                            target = export_result(api.download(job['id']), item['path'], output, job['id'], job['sha256'])
                            self.events.put(('row', iid, '完成 · 缓存复用' if job['cache_hit'] else '完成', str(target)))
                            del waiting[iid]
                        elif job['state'] == 'failed':
                            failures += 1
                            self.events.put(('error', iid, job.get('error') or '解析失败，请重试'))
                            del waiting[iid]
                        else:
                            item['errors'] = 0
                            text = '排队中 · 第{}位'.format(job['queue_position']) if job['state'] == 'queued' else job.get('message', '正在解析')
                            self.events.put(('row', iid, text, None))
                    except Exception as error:
                        item['errors'] += 1
                        if item['errors'] >= 5:
                            failures += 1
                            self.events.put(('error', iid, str(error)))
                            del waiting[iid]
                        else:
                            self.events.put(('row', iid, '操作未完成，正在重试', None))
                cancel.wait(2)
        finally:
            self.events.put(('done', failures))

    def drain(self):
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == 'login_result':
                    _, revision, error, text = event
                    if revision != self.connection_revision or self.closing.is_set():
                        continue
                    self.login_pending = False
                    if error:
                        self.ssh_session.close()
                        self.connection.set(error)
                        if self.login_window is not None:
                            self.login_message.set(error)
                    else:
                        self.connection.set(text)
                        self.status.set('已登录，添加 PDF 并选择保存位置后开始解析')
                        if self.login_window is not None:
                            self.login_password.set('')
                            self.login_window.destroy()
                            self.login_window = None
                        self.refresh_service_panel()
                    self.service_controls()
                    self._login_controls()
                    continue
                if event[0] == 'service_result':
                    self.service_pending = False
                    _, action, states, error = event
                    if states is None:
                        self.service_state = 'unknown'
                        text = '状态未知：无法确认远端是否运行，可重试开启或关闭'
                    else:
                        self.service_enabled.set(any(states.values()))
                        self.service_state = 'on' if all(states.values()) else ('partial' if any(states.values()) else 'off')
                        text = {'on': '已开启：入口和 GPU worker 均在运行',
                                'off': '已关闭：入口和 GPU worker 均已停止',
                                'partial': '部分开启：入口'+('运行中' if states['gateway'] else '已停止')+
                                           '，GPU worker '+('运行中' if states['worker'] else '已停止')}[self.service_state]
                        self.connection.set('共享服务已开启' if self.service_state == 'on' else '共享服务尚未全部启动')
                    self.service_text.set(text+('；本次操作失败，请重试' if error else ''))
                    self.service_controls()
                    if error and action != 'check':
                        messagebox.showerror('服务操作未完成', error, parent=self.root)
                    if self.close_after_service:
                        self.close_after_service = False
                        self.close()
                    elif self.service_state == 'on':
                        threading.Thread(target=self.check_connection, daemon=True).start()
                    continue
                if event[0] == 'shutdown_result':
                    self.shutting_down = False
                    if event[1]:
                        self.closing.clear()
                        self._login_controls()
                        self.status.set('共享服务停止失败，请再次关闭窗口重试')
                        if hasattr(self, 'service_switch'):
                            for widget in (self.clear_button, self.output_button, self.output_entry):
                                widget.configure(state='disabled' if self.busy else 'normal')
                            self.service_state = 'unknown'
                            self.refresh_service_status()
                        messagebox.showerror('共享服务未完全停止', event[1], parent=self.root)
                    else:
                        self.close_login_connection()
                        self._destroyed = True
                        self.root.destroy()
                        return
                    continue
                if event[0] == 'done':
                    # 即使正在关闭，也必须收敛批次状态；停机失败后窗口仍需可用。
                    self.busy = False
                    self.progress.stop()
                if self.closing.is_set() and self.settings.get('manage_shared_service_on_close', False):
                    continue
                if event[0] == 'connection':
                    if len(event) < 3 or event[2] == self.connection_revision:
                        self.connection.set(event[1])
                elif event[0] in ('row', 'error'):
                    iid, text = event[1], event[2]
                    if iid not in self.rows:
                        continue
                    row = self.rows[iid]
                    if event[0] == 'error':
                        row['state'] = 'failed'
                        row['error'] = text
                        text = '失败 · 双击查看原因'
                    elif event[3]:
                        row.update(state='completed', output=event[3])
                    self.tree.set(iid, 'state', text)
                elif event[0] == 'done':
                    self.busy = False
                    self.progress.stop()
                    for widget in (self.start_button, self.clear_button, self.settings_button, self.output_button, self.output_entry):
                        widget.configure(state='normal')
                    self.status.set('本批处理结束，{}篇失败；完成的文件可双击打开结果'.format(event[1]) if event[1] else '处理完成，双击文件可打开结果目录')
                    if hasattr(self, 'service_switch'):
                        if self.batch_cancel.is_set():
                            for iid, row in self.rows.items():
                                if row['state'] != 'completed':
                                    self.tree.set(iid, 'state', '处理已中断，可重新开始')
                            self.status.set('本批监控已停止；已完成结果保留，开启服务后可重新开始')
                        self.service_controls()
        except queue.Empty:
            pass
        if not self._destroyed:
            self.root.after(100, self.drain)

    def open_result(self):
        selected = self.tree.selection()
        if selected:
            row = self.rows[selected[0]]
            if row['state'] == 'failed':
                messagebox.showerror('解析未完成', row.get('error', '请重试'), parent=self.root)
                return
            path = row.get('output')
        else:
            path = self.output.get()
        if path and Path(path).is_dir():
            os.startfile(path)

    def close(self):
        if self.shutting_down or self._destroyed:
            return
        if getattr(self, 'service_pending', False):
            self.close_login_connection()
            self.close_after_service = True
            self.status.set('等待当前服务操作完成，随后停止全部服务并关闭…')
            self.service_controls()
            return
        if self.settings.get('manage_shared_service_on_close', False):
            self.closing.set()
            self.close_login_connection()
            self.shutting_down = True
            for widget in (self.start_button, self.clear_button, self.settings_button, self.output_button, self.output_entry):
                widget.configure(state='disabled')
            self.status.set('正在停止 GPU 模型、worker 和内网入口，请稍候…')
            threading.Thread(target=self.stop_services_and_close, daemon=False).start()
            return
        if self.busy and not messagebox.askyesno('关闭窗口', '已提交的任务仍会继续。下次添加同一PDF可取回结果。现在关闭窗口？', parent=self.root):
            return
        self.closing.set()
        self.close_login_connection()
        self._destroyed = True
        self.root.destroy()

    def stop_services_and_close(self):
        try:
            stop_shared_services()
            error = None
        except Exception as failure:
            error = str(failure)
        self.events.put(('shutdown_result', error))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('pdfs', nargs='*')
    args = parser.parse_args()
    application = PdfApp()
    application.add_files(args.pdfs)
    application.root.mainloop()
