using System;
using System.IO;
using System.Text;
using System.Drawing;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Threading;
using System.Threading.Tasks;
using System.Net.Http;
using System.Windows.Forms;
using System.Web.Script.Serialization;
using System.Collections.Generic;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace Sam2Shared {
    static class SharedProgram {
        public static string RuntimeRoot;
        public static readonly string DataRoot=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"ResearchGpuTools","SAM2");
        [DllImport("kernel32",CharSet=CharSet.Unicode,SetLastError=true)]static extern bool SetDllDirectory(string path);
        [DllImport("user32.dll")]static extern bool SetProcessDPIAware();
        [STAThread]static void Main(){
            bool created;
            using(var instance=new Mutex(true,@"Local\ResearchGpuToolsSam2",out created)){
                if(!created){MessageBox.Show("SAM2对象跟踪已在运行，请切换到已有窗口。","SAM2对象跟踪");return;}
                try{
                    SetProcessDPIAware();Application.EnableVisualStyles();Application.SetCompatibleTextRenderingDefault(false);
                    string hash;using(var sha=SHA256.Create())using(var input=File.OpenRead(Application.ExecutablePath))hash=BitConverter.ToString(sha.ComputeHash(input)).Replace("-","").Substring(0,16);
                    RuntimeRoot=Path.Combine(DataRoot,"runtime",hash);Directory.CreateDirectory(RuntimeRoot);
                    foreach(string name in new[]{"Microsoft.Web.WebView2.Core.dll","Microsoft.Web.WebView2.WinForms.dll","WebView2Loader.dll","shared-bridge.js","ServiceTunnel.exe"}){
                        string path=Path.Combine(RuntimeRoot,name);
                        if(!File.Exists(path))using(var input=Assembly.GetExecutingAssembly().GetManifestResourceStream(name))using(var output=File.Create(path))input.CopyTo(output);
                    }
                    SetDllDirectory(RuntimeRoot);
                    AppDomain.CurrentDomain.AssemblyResolve+=(sender,args)=>{string path=Path.Combine(RuntimeRoot,new AssemblyName(args.Name).Name+".dll");return File.Exists(path)?Assembly.LoadFrom(path):null;};
                    Run();
                }catch(Exception e){MessageBox.Show("SAM2对象跟踪无法打开：\n"+e.Message,"启动失败",MessageBoxButtons.OK,MessageBoxIcon.Error);}
            }
        }
        public static string Resource(string name){using(var reader=new StreamReader(Assembly.GetExecutingAssembly().GetManifestResourceStream(name),Encoding.UTF8))return reader.ReadToEnd();}
        [MethodImpl(MethodImplOptions.NoInlining)]static void Run(){Application.Run(new SharedForm());}
    }
    sealed class SharedForm:Form {
        readonly WebView2 browser=new WebView2();
        readonly TextBox server=new TextBox(),username=new TextBox(),password=new TextBox();
        readonly Button connect=new Button(),retry=new Button(),disconnect=new Button();
        readonly CheckBox remember=new CheckBox();
        readonly Panel overlay=new Panel();
        readonly Label heading=new Label(),detail=new Label();
        readonly ToolStripStatusLabel footer=new ToolStripStatusLabel();
        readonly JavaScriptSerializer json=new JavaScriptSerializer();
        readonly CancellationTokenSource lifetime=new CancellationTokenSource();
        SharedPolicy policy;
        SharedTransport transport;
        ServiceTunnelClient tunnel;
        SharedSettings settings;
        CancellationTokenSource connectionAttempt;
        int connectionGeneration;
        string scriptId,saveFolder=Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments);
        bool initialized,connecting,saving,closing,allowClose;
        int uploading;
        Task saveTask,uploadTask,disconnectTask,browserInitialization;
        ulong navigationId;
        SharedUploadSelection selectedFile;
        readonly string settingsPath=Path.Combine(SharedProgram.DataRoot,"settings.dpapi");
        public SharedForm(){
            Text="SAM2对象跟踪 · SAM 2.1 Large";StartPosition=FormStartPosition.CenterScreen;
            Font=new Font("Microsoft YaHei UI",10);MinimumSize=new Size(960,680);
            Size=new Size(Math.Min(1450,Screen.PrimaryScreen.WorkingArea.Width-60),Math.Min(1000,Screen.PrimaryScreen.WorkingArea.Height-60));
            BackColor=Color.FromArgb(243,245,248);ForeColor=Color.FromArgb(32,43,58);
            var strip=new StatusStrip();strip.Items.Add(footer);Controls.Add(strip);
            var host=new Panel{Dock=DockStyle.Fill};Controls.Add(host);host.BringToFront();
            browser.Dock=DockStyle.Fill;host.Controls.Add(browser);
            overlay.Dock=DockStyle.Fill;overlay.BackColor=BackColor;host.Controls.Add(overlay);overlay.BringToFront();
            heading.SetBounds(36,42,1050,70);heading.Font=new Font(Font.FontFamily,22,FontStyle.Bold);heading.ForeColor=ForeColor;heading.Anchor=AnchorStyles.Top|AnchorStyles.Left|AnchorStyles.Right;
            detail.SetBounds(38,130,1100,200);detail.ForeColor=Color.FromArgb(70,85,105);detail.Anchor=AnchorStyles.Top|AnchorStyles.Left|AnchorStyles.Right;
            retry.SetBounds(38,340,220,44);retry.Text="重试连接";retry.Click+=async(s,e)=>await Connect();
            overlay.Controls.AddRange(new Control[]{heading,detail,retry});
            var bar=new TableLayoutPanel{Dock=DockStyle.Top,AutoSize=true,AutoSizeMode=AutoSizeMode.GrowAndShrink,ColumnCount=8,RowCount=3,Padding=new Padding(10,8,10,8),BackColor=Color.White};
            bar.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));bar.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,34));bar.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));bar.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,30));bar.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));bar.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,36));bar.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));bar.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            bar.RowStyles.Add(new RowStyle(SizeType.AutoSize));bar.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            var entryLabel=new Label{Text="服务器",AutoSize=true,Anchor=AnchorStyles.Left};
            var userLabel=new Label{Text="用户名",AutoSize=true,Anchor=AnchorStyles.Left};
            var passwordLabel=new Label{Text="密码",AutoSize=true,Anchor=AnchorStyles.Left};
            server.Dock=DockStyle.Fill;username.Dock=DockStyle.Fill;password.Dock=DockStyle.Fill;password.UseSystemPasswordChar=true;password.MaxLength=512;
            remember.Text="记住密码（仅本机）";remember.Checked=false;remember.AutoSize=true;remember.Anchor=AnchorStyles.Left;
            connect.Text="登录";connect.AutoSize=true;connect.Padding=new Padding(12,4,12,4);connect.Dock=DockStyle.Fill;connect.Click+=async(s,e)=>await Connect();
            disconnect.Text="断开";disconnect.AutoSize=true;disconnect.Padding=new Padding(12,4,12,4);disconnect.Enabled=false;disconnect.Click+=async(s,e)=>await Disconnect(true);
            foreach(var button in new[]{connect,retry}){button.BackColor=Color.FromArgb(24,95,193);button.ForeColor=Color.White;button.FlatStyle=FlatStyle.Flat;button.FlatAppearance.BorderSize=0;}
            bar.Controls.Add(entryLabel,0,0);bar.Controls.Add(server,1,0);bar.Controls.Add(userLabel,2,0);bar.Controls.Add(username,3,0);bar.Controls.Add(passwordLabel,4,0);bar.Controls.Add(password,5,0);bar.Controls.Add(connect,6,0);bar.Controls.Add(disconnect,7,0);
            bar.Controls.Add(remember,1,1);bar.SetColumnSpan(remember,3);
            var hint=new Label{Text="使用服务器账号登录。断开或关闭窗口只关闭本机连接，服务器任务会继续。",ForeColor=Color.FromArgb(70,85,105),AutoSize=true,Dock=DockStyle.Fill,Margin=new Padding(3,8,3,2)};bar.Controls.Add(hint,0,2);bar.SetColumnSpan(hint,8);
            Controls.Add(bar);host.BringToFront();
            try{settings=SharedSettings.Load(settingsPath);}catch{
                // 保留无法解密的原文件；新登录使用独立设置，避免覆盖旧迁移资料。
                settingsPath=Path.Combine(SharedProgram.DataRoot,"settings.ssh.dpapi");
                try{settings=SharedSettings.Load(settingsPath);}catch{settings=new SharedSettings();}
            }
            server.Text=settings.SSHHost;username.Text=settings.Username;remember.Checked=settings.RememberPassword;password.Text=remember.Checked?settings.Password:"";
            try{settings.Save(settingsPath);}catch{footer.Text="本机登录信息无法保存，请检查设置文件的写入权限后重试。";}
            remember.CheckedChanged+=(s,e)=>{if(!remember.Checked){settings.RememberPassword=false;settings.Password="";try{settings.Save(settingsPath);}catch{footer.Text="暂时无法更新本机密码保存选项。";}}};
            // 修改账号或入口时清除已填充的旧密码，避免意外复用。
            EventHandler resetRemembered=(s,e)=>{if(remember.Checked){remember.Checked=false;password.Clear();}};
            server.TextChanged+=resetRemembered;username.TextChanged+=resetRemembered;
            password.KeyDown+=async(s,e)=>{if(e.KeyCode==Keys.Enter){e.SuppressKeyPress=true;await Connect();}};
            ShowState("登录 SAM2","输入服务器用户名和密码后点击登录。每台电脑使用独立的文件会话和任务。",false);
            Shown+=async(s,e)=>{if(remember.Checked && !String.IsNullOrEmpty(password.Text))await Connect();};
            FormClosing+=OnClosing;
            FormClosed+=(s,e)=>{lifetime.Cancel();if(transport!=null)transport.Dispose();if(tunnel!=null)tunnel.Dispose();browser.Dispose();};
        }
        void ShowState(string title,string message,bool failed){overlay.Visible=true;overlay.BringToFront();heading.Text=title;detail.Text=message;retry.Visible=failed;footer.Text=title;}
        async Task Connect(){
            if(connecting||closing)return;
            if(saving||uploading>0){MessageBox.Show(this,"正在上传或保存文件，请完成后再修改连接。","请稍候");return;}
            connecting=true;int generation=++connectionGeneration;
            var cancellation=CancellationTokenSource.CreateLinkedTokenSource(lifetime.Token);connectionAttempt=cancellation;
            connect.Enabled=false;retry.Enabled=false;server.Enabled=false;username.Enabled=false;password.Enabled=false;remember.Enabled=false;disconnect.Enabled=true;
            ShowState("正在登录服务器","正在验证登录信息并建立连接，请稍候…",false);
            ServiceTunnelClient nextTunnel=null;bool keep=false;
            try{
                var previous=tunnel;if(transport!=null){transport.Dispose();transport=null;}policy=null;
                if(previous!=null)await previous.StopAsync();
                if(tunnel==previous)tunnel=null;
                cancellation.Token.ThrowIfCancellationRequested();
                string hostName=server.Text.Trim(),userName=username.Text.Trim(),secret=password.Text;
                nextTunnel=new ServiceTunnelClient(Path.Combine(SharedProgram.RuntimeRoot,"ServiceTunnel.exe"));tunnel=nextTunnel;
                var expectedTunnel=nextTunnel;
                nextTunnel.Disconnected+=message=>{if(closing||IsDisposed)return;try{BeginInvoke((Action)(async()=>{if(tunnel!=expectedTunnel)return;await Disconnect(false,true);if(!closing)ShowState("连接已断开",message,true);}));}catch(InvalidOperationException){}};
                var ready=await Task.Run(()=>nextTunnel.StartAsync(hostName,22,userName,secret,settings.ClientId,settings.ComputerLabel,cancellation.Token));
                if(generation!=connectionGeneration || closing)throw new OperationCanceledException();
                var nextPolicy=new SharedPolicy(ready.Endpoint);var nextTransport=new SharedTransport(nextPolicy,ready.AccessCode);
                transport=nextTransport;policy=nextPolicy;
                await EnsureBrowserInitialized();
                cancellation.Token.ThrowIfCancellationRequested();
                if(generation!=connectionGeneration || closing)throw new OperationCanceledException();
                if(scriptId!=null)browser.CoreWebView2.RemoveScriptToExecuteOnDocumentCreated(scriptId);
                string addedScript=await browser.CoreWebView2.AddScriptToExecuteOnDocumentCreatedAsync(SharedProgram.Resource("shared-bridge.js").Replace("__SAM2_SHARED_ORIGIN__",json.Serialize(nextPolicy.Origin)));
                if(generation!=connectionGeneration || closing || cancellation.IsCancellationRequested){browser.CoreWebView2.RemoveScriptToExecuteOnDocumentCreated(addedScript);throw new OperationCanceledException();}
                scriptId=addedScript;
                string healthNote=null;
                using(var request=new HttpRequestMessage(HttpMethod.Get,nextPolicy.Origin+"/local/health"))
                using(var response=await nextTransport.SendAsync(request,cancellation.Token)){
                    if((int)response.StatusCode==401 || (int)response.StatusCode==403)throw new IOException("本次登录已失效，请重新登录或联系维护者。");
                    if((int)response.StatusCode==503)healthNote="GPU 暂时离线，进入工作台后可重试或恢复已完成结果。";
                    else{response.EnsureSuccessStatusCode();try{SharedPolicy.CheckHealth(await response.Content.ReadAsStringAsync());}catch(ArgumentException e){healthNote=e.Message;}}
                }
                if(generation!=connectionGeneration || closing)throw new OperationCanceledException();
                settings.SSHHost=hostName;settings.SSHPort=22;settings.Username=userName;settings.Password=secret;settings.RememberPassword=remember.Checked;
                settings.Save(settingsPath);if(!remember.Checked){password.Clear();settings.Password="";}
                browser.CoreWebView2.Navigate(policy.Origin+"/local/");footer.Text=healthNote??"已登录 · SAM 2.1 Large · CUDA";connect.Text="重新连接";keep=true;
            }catch(WebView2RuntimeNotFoundException){if(!closing && generation==connectionGeneration)ShowState("需要 Microsoft Edge WebView2 Runtime","本机未安装 WebView2 Runtime。请从微软官方页面安装 Evergreen Standalone Installer（x64），然后重新打开工作台：\nhttps://developer.microsoft.com/microsoft-edge/webview2/\n\n无需安装 Python、CUDA、SAM2 模型或 SSH。",true);}
            catch(OperationCanceledException){if(!closing && generation==connectionGeneration)ShowState("已断开","本机连接已关闭，服务器任务不受影响。",false);}
            catch(IOException error){if(!closing && generation==connectionGeneration)ShowState("登录尚未完成",error.Message,true);}
            catch(Exception){if(!closing && generation==connectionGeneration)ShowState("登录尚未完成","请检查服务器登录信息和网络后重试。",true);}
            if(!keep && nextTunnel!=null){if(tunnel==nextTunnel){tunnel=null;if(transport!=null){transport.Dispose();transport=null;}policy=null;}await nextTunnel.StopAsync();}
            cancellation.Dispose();if(connectionAttempt==cancellation)connectionAttempt=null;
            if(generation==connectionGeneration){connecting=false;UpdateLoginControls();}
        }
        void UpdateLoginControls(){if(IsDisposed)return;connect.Enabled=!connecting;retry.Enabled=!connecting;server.Enabled=!connecting;username.Enabled=!connecting;password.Enabled=!connecting;remember.Enabled=!connecting;disconnect.Enabled=tunnel!=null||connecting;}
        Task Disconnect(bool show,bool force=false){
            if(disconnectTask!=null && !disconnectTask.IsCompleted)return disconnectTask;
            disconnectTask=DisconnectCore(show,force);return disconnectTask;
        }
        async Task DisconnectCore(bool show,bool force){
            if(!force && !closing && (saving||uploading>0)){MessageBox.Show(this,"正在上传或保存文件，请完成后再断开。","请稍候");return;}
            connecting=true;connect.Enabled=false;retry.Enabled=false;disconnect.Enabled=false;
            ++connectionGeneration;if(connectionAttempt!=null)connectionAttempt.Cancel();
            navigationId=0;
            var previous=tunnel;tunnel=null;if(transport!=null){transport.Dispose();transport=null;}policy=null;
            if(initialized && browser.CoreWebView2!=null)browser.CoreWebView2.Stop();
            if(previous!=null)await previous.StopAsync();
            connecting=false;if(!closing){UpdateLoginControls();if(show)ShowState("已断开","只关闭了本机连接。重新登录后可继续查看本人的服务器任务。",false);}
        }
        async Task EnsureBrowserInitialized(){
            if(initialized)return;
            if(browserInitialization==null)browserInitialization=InitializeBrowser();
            var current=browserInitialization;
            try{await current;}catch{if(browserInitialization==current)browserInitialization=null;throw;}
        }
        async Task InitializeBrowser(){
            var environment=await CoreWebView2Environment.CreateAsync(null,Path.Combine(SharedProgram.DataRoot,"webview"));await browser.EnsureCoreWebView2Async(environment);
            var core=browser.CoreWebView2;core.Settings.AreDevToolsEnabled=false;core.Settings.AreDefaultContextMenusEnabled=false;core.Settings.IsStatusBarEnabled=false;
            core.Settings.AreHostObjectsAllowed=false;core.Settings.IsPasswordAutosaveEnabled=false;core.Settings.IsGeneralAutofillEnabled=false;
            core.NavigationStarting+=(s,e)=>{if(e.IsRedirected || policy==null || !policy.IsWorkbench(e.Uri)){e.Cancel=true;footer.Text="已阻止离开校园网工作台或重定向导航。";}else navigationId=e.NavigationId;};
            core.NewWindowRequested+=(s,e)=>{e.Handled=true;footer.Text="请使用结果区的“另存为”保存文件；预览在工作台内显示。";};
            core.FrameNavigationStarting+=(s,e)=>{e.Cancel=true;};
            core.PermissionRequested+=(s,e)=>{e.State=CoreWebView2PermissionState.Deny;};
            core.DownloadStarting+=(s,e)=>{e.Cancel=true;footer.Text="请点击“蒙版 ZIP 另存为…”或“视频另存为…”选择本机保存位置。";};
            core.WebMessageReceived+=OnMessage;
            core.AddWebResourceRequestedFilter("*",CoreWebView2WebResourceContext.All);core.WebResourceRequested+=OnResource;
            core.NavigationCompleted+=(s,e)=>{if(closing || tunnel==null || policy==null || navigationId!=e.NavigationId)return;if(e.IsSuccess){overlay.Visible=false;footer.Text="已连接 · SAM 2.1 Large · CUDA";}else ShowState("工作台载入未完成","请检查校园网或重试连接。错误："+e.WebErrorStatus,true);};
            initialized=true;
        }
        async void OnResource(object sender,CoreWebView2WebResourceRequestedEventArgs e){
            var deferral=e.GetDeferral();bool upload=false;
            try{
                if(closing || policy==null || !policy.IsResource(e.Request.Uri))throw new ArgumentException("已阻止外部资源或未授权接口。");
                string method=e.Request.Method.ToUpperInvariant();
                if(method!="GET" && method!="HEAD" && method!="POST")throw new ArgumentException("不允许的请求方法。");
                upload=method=="POST" && new Uri(e.Request.Uri).AbsolutePath=="/local/load";
                if(upload){upload=false;throw new ArgumentException("请使用“选择图片或视频”按钮重新选择文件，由桌面程序完整上传。");}
                using(var request=new HttpRequestMessage(new HttpMethod(method),e.Request.Uri)){
                    if(e.Request.Content!=null){request.Content=new StreamContent(e.Request.Content,256*1024);foreach(string name in new[]{"Content-Type","Content-Length"})if(e.Request.Headers.Contains(name))request.Content.Headers.TryAddWithoutValidation(name,e.Request.Headers.GetHeader(name));}
                    foreach(string name in new[]{"Range","If-Range","Accept"})if(e.Request.Headers.Contains(name))request.Headers.TryAddWithoutValidation(name,e.Request.Headers.GetHeader(name));
                    var response=await transport.SendAsync(request,lifetime.Token);
                    Stream stream;
                    try{stream=new SharedResponseStream(await response.Content.ReadAsStreamAsync(),response);}catch{response.Dispose();throw;}
                    var headers=new StringBuilder();
                    foreach(string name in new[]{"Content-Type","Content-Length","Content-Range","Content-Disposition"}){IEnumerable<string> values;if(response.Content.Headers.TryGetValues(name,out values))headers.Append(name+": "+String.Join(", ",values)+"\r\n");}
                    IEnumerable<string> ranges;if(response.Headers.TryGetValues("Accept-Ranges",out ranges))headers.Append("Accept-Ranges: "+String.Join(", ",ranges)+"\r\n");
                    headers.Append("Cache-Control: no-store\r\nContent-Security-Policy: default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self'; connect-src 'self'; media-src 'self'; base-uri 'none'; form-action 'none'; object-src 'none'; frame-src 'none'\r\n");
                    e.Response=browser.CoreWebView2.Environment.CreateWebResourceResponse(stream,(int)response.StatusCode,response.ReasonPhrase,headers.ToString());
                }
            }catch(Exception error){
                if(!closing && browser.CoreWebView2!=null)e.Response=browser.CoreWebView2.Environment.CreateWebResourceResponse(new MemoryStream(Encoding.UTF8.GetBytes(json.Serialize(new{error=error is ArgumentException?error.Message:"校园网入口暂时无法连接，请重试。"}))),error is ArgumentException?403:503,"Unavailable","Content-Type: application/json; charset=utf-8\r\nCache-Control: no-store");
            }finally{if(upload)uploading--;deferral.Complete();}
        }
        async void OnMessage(object sender,CoreWebView2WebMessageReceivedEventArgs e){
            if(closing || policy==null || !policy.IsWorkbench(e.Source) || browser.Source==null || !policy.IsWorkbench(browser.Source.ToString()))return;
            string id=null;
            try{
                var value=json.Deserialize<Dictionary<string,object>>(e.TryGetWebMessageAsString());id=Convert.ToString(value["id"]);
                if(String.IsNullOrEmpty(id)||id.Length>80)throw new ArgumentException("未知桌面操作。");
                string action=Convert.ToString(value["action"]);
                if(action=="choose"){
                    if(uploading>0)throw new IOException("正在上传文件，请完成后再选择。");
                    using(var dialog=new OpenFileDialog()){
                        dialog.Title="选择要上传到校园网 SAM2 的图片或视频";dialog.CheckFileExists=true;dialog.Multiselect=false;
                        dialog.Filter="图片或视频|*.mp4;*.mov;*.mkv;*.avi;*.webm;*.m4v;*.jpg;*.jpeg;*.png;*.bmp;*.tif;*.tiff;*.webp|所有文件|*.*";
                        if(dialog.ShowDialog(this)!=DialogResult.OK){Reply(id,null,true,null);return;}
                        selectedFile=null;selectedFile=new SharedUploadSelection(dialog.FileName);
                        ReplyResult(id,new{name=selectedFile.Name,size=selectedFile.Size});
                    }
                }else if(action=="upload"){
                    if(uploading>0)throw new IOException("正在上传文件，请稍候。");
                    if(selectedFile==null)throw new IOException("请先选择图片或视频。");
                    var options=value["options"] as Dictionary<string,object>;
                    if(options==null)throw new ArgumentException("文件载入参数无效。");
                    uploadTask=Upload(options,id);await uploadTask;
                }else if(action=="save"){
                    if(saving)throw new IOException("正在保存另一份结果，请稍候。");saveTask=Save(Convert.ToString(value["path"]),id);await saveTask;
                }else throw new ArgumentException("未知桌面操作。");
            }
            catch(Exception error){if(id!=null)Reply(id,null,false,error.Message);}
        }
        void ReplyResult(string id,object result){if(!closing && !IsDisposed && browser.CoreWebView2!=null)browser.CoreWebView2.PostWebMessageAsJson(json.Serialize(new{id=id,result=result}));}
        async Task Upload(Dictionary<string,object> options,string id){
            uploading++;footer.Text="正在校验并上传完整源文件，请保持窗口打开…";
            try{
                using(var request=new HttpRequestMessage(HttpMethod.Post,policy.Origin+"/local/load")){
                    request.Content=await selectedFile.OpenContentAsync(options,lifetime.Token);
                    using(var response=await transport.SendAsync(request,lifetime.Token)){
                        string raw=await response.Content.ReadAsStringAsync();
                        if(!response.IsSuccessStatusCode){
                            string message="上传失败：HTTP "+(int)response.StatusCode;
                            try{var value=json.Deserialize<Dictionary<string,object>>(raw);if(value.ContainsKey("error"))message=Convert.ToString(value["error"]);}catch{}
                            throw new IOException(message);
                        }
                        ReplyResult(id,json.DeserializeObject(raw));footer.Text="完整源文件已上传，等待 GPU 载入。";
                    }
                }
            }finally{uploading--;}
        }
        void Reply(string id,string path,bool cancelled,string error){if(!closing && !IsDisposed && browser.CoreWebView2!=null)browser.CoreWebView2.PostWebMessageAsJson(json.Serialize(new{id=id,path=path,cancelled=cancelled,error=error}));}
        async Task Save(string path,string id){
            Uri uri=policy.ResultUri(path);string destination;
            using(var dialog=new SaveFileDialog()){
                string ext=Path.GetExtension(uri.AbsolutePath);dialog.Title="保存本人 SAM2 结果到本机";dialog.Filter=ext==".mp4"?"叠加视频 (*.mp4)|*.mp4":"蒙版与参数 (*.zip)|*.zip";
                dialog.DefaultExt=ext.TrimStart('.');dialog.AddExtension=true;dialog.OverwritePrompt=true;dialog.InitialDirectory=saveFolder;dialog.FileName="SAM2-"+uri.Segments[3].TrimEnd('/')+"-"+Path.GetFileName(uri.AbsolutePath);
                if(dialog.ShowDialog(this)!=DialogResult.OK){Reply(id,null,true,null);return;}destination=dialog.FileName;
            }
            saving=true;footer.Text="正在保存结果，请保持窗口打开…";
            try{using(var request=new HttpRequestMessage(HttpMethod.Get,uri))using(var response=await transport.SendAsync(request,lifetime.Token)){
                    if((int)response.StatusCode==401 || (int)response.StatusCode==403)throw new IOException("本次登录已失效，请重新登录后保存本人结果。");response.EnsureSuccessStatusCode();
                    using(var stream=await response.Content.ReadAsStreamAsync())await SharedResultWriter.WriteAsync(stream,destination,lifetime.Token,response.Content.Headers.ContentLength);
                }saveFolder=Path.GetDirectoryName(destination);footer.Text="已保存到本机："+destination;Reply(id,destination,false,null);
            }finally{saving=false;}
        }
        async void OnClosing(object sender,FormClosingEventArgs e){
            if(allowClose)return;e.Cancel=true;if(closing)return;
            bool busy=saving||uploading>0;
            if(initialized && browser.CoreWebView2!=null)try{busy=busy||(await browser.CoreWebView2.ExecuteScriptAsync("typeof busy!=='undefined' && busy"))=="true";}catch{}
            if(busy && MessageBox.Show(this,"当前有上传、保存或处理操作。退出会中断本机上传和下载；已提交到服务器的追踪会继续，重开可恢复。确定退出？","退出 SAM2对象跟踪",MessageBoxButtons.YesNo,MessageBoxIcon.Warning)!=DialogResult.Yes)return;
            closing=true;lifetime.Cancel();if(saveTask!=null)try{await saveTask;}catch{}if(uploadTask!=null)try{await uploadTask;}catch{}await Disconnect(false);allowClose=true;Close();
        }
    }
}
