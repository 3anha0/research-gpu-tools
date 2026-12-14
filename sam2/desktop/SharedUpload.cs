using System;
using System.IO;
using System.Globalization;
using System.Collections.Generic;
using System.Net.Http;
using System.Security.Cryptography;
using System.Threading;
using System.Threading.Tasks;

namespace Sam2Shared {
    // 文件路径仅来自原生选择框，绝不接受网页消息传入的任意路径。
    public sealed class SharedUploadSelection {
        readonly string path;
        readonly DateTime modified;
        public string Name{get;private set;}
        public long Size{get;private set;}
        public SharedUploadSelection(string selectedPath){
            path=Path.GetFullPath(selectedPath);var info=new FileInfo(path);
            if(!info.Exists)throw new IOException("所选文件不存在，请重新选择。");
            Size=info.Length;modified=info.LastWriteTimeUtc;Name=info.Name;
            if(Size<=0)throw new IOException("所选文件为空，请选择已保存完整的图片或视频。");
            if(Size>8L*1024*1024*1024)throw new IOException("单个源文件最多8 GiB，请先裁剪或压缩。");
        }
        public async Task<MultipartFormDataContent> OpenContentAsync(IDictionary<string,object> options,CancellationToken token){
            token.ThrowIfCancellationRequested();
            var now=new FileInfo(path);
            if(!now.Exists || now.Length!=Size || now.LastWriteTimeUtc!=modified)throw new IOException("文件在选择后已变化，请重新选择，等待保存完整后再上传。");
            FileStream stream=null;MultipartFormDataContent content=null;
            try{
                stream=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.Read,256*1024,FileOptions.Asynchronous|FileOptions.SequentialScan);
                if(stream.Length!=Size)throw new IOException("文件大小已变化，请重新选择。");
                FileStream source=stream;
                string digest=await Task.Run(()=>{
                    using(var hash=SHA256.Create()){
                        var buffer=new byte[256*1024];int count;
                        while((count=source.Read(buffer,0,buffer.Length))>0){token.ThrowIfCancellationRequested();hash.TransformBlock(buffer,0,count,buffer,0);}
                        hash.TransformFinalBlock(new byte[0],0,0);return BitConverter.ToString(hash.Hash).Replace("-","").ToLowerInvariant();
                    }
                },token);
                token.ThrowIfCancellationRequested();stream.Position=0;
                content=new MultipartFormDataContent("sam2native"+Guid.NewGuid().ToString("N"));
                foreach(string key in new[]{"start","seconds","max_side","processing_fps"}){
                    object value;if(options!=null && options.TryGetValue(key,out value))content.Add(new StringContent(Convert.ToString(value,CultureInfo.InvariantCulture)),key);
                }
                content.Add(new StringContent(Size.ToString(CultureInfo.InvariantCulture)),"source_size");
                content.Add(new StringContent(digest),"source_sha256");
                content.Add(new StreamContent(stream,256*1024),"file",Name);stream=null;
                return content;
            }catch{if(content!=null)content.Dispose();throw;}
            finally{if(stream!=null)stream.Dispose();}
        }
    }
}
