// Decode one staged local MP4 with the Windows media stack. No shell, URL or command input.
using System;
using System.IO;
using Windows.Foundation;
using Windows.Media.Editing;
using Windows.Media.MediaProperties;
using Windows.Media.Transcoding;
using Windows.Storage;
using Windows.Storage.Streams;

internal static class Frames
{
    // A synchronous console entry point avoids requiring the Windows SDK reference assemblies.
    static void Wait(IAsyncInfo call) {
        while (call.Status == AsyncStatus.Started)
            System.Threading.Thread.Sleep(12);
        if (call.Status == AsyncStatus.Error) throw call.ErrorCode;
        if (call.Status != AsyncStatus.Completed) throw new OperationCanceledException();
    }
    static T Finish<T>(IAsyncOperation<T> call) {
        try { Wait(call); return call.GetResults(); }
        finally { call.Close(); }
    }
    static T Finish<T, P>(IAsyncOperationWithProgress<T, P> call) {
        try { Wait(call); return call.GetResults(); }
        finally { call.Close(); }
    }
    static void Finish<P>(IAsyncActionWithProgress<P> call) {
        try { Wait(call); call.GetResults(); }
        finally { call.Close(); }
    }

    private static bool Audio(StorageFolder folder, StorageFile source)
    {
        try
        {
            StorageFile dest = Finish(folder.CreateFileAsync("sound.m4a", CreationCollisionOption.FailIfExists));
            var profile = MediaEncodingProfile.CreateM4a(AudioEncodingQuality.Low);
            var job = Finish(new MediaTranscoder().PrepareFileTranscodeAsync(source, dest, profile));
            if (!job.CanTranscode) return false;
            Finish(job.TranscodeAsync());
            long size = new FileInfo(dest.Path).Length;
            return size > 256 && size <= 10 * 1024 * 1024;
        }
        catch (Exception) { return false; }
    }

    private static void Sample(MediaComposition movie, int index, int milliseconds, int width, int height)
    {
        using (var frame = Finish(movie.GetThumbnailAsync(TimeSpan.FromMilliseconds(milliseconds),
                                                          width, height, VideoFramePrecision.NearestFrame)))
        {
            if (frame.Size < 128 || frame.Size > 2 * 1024 * 1024) throw new InvalidDataException();
            using (var reader = new DataReader(frame.GetInputStreamAt(0)))
            {
                int size = (int)frame.Size;
                if (Finish(reader.LoadAsync((uint)size)) != size) throw new EndOfStreamException();
                byte[] bytes = new byte[size];
                reader.ReadBytes(bytes);
                using (var output = File.Open("frame" + index + ".jpg", FileMode.CreateNew, FileAccess.Write))
                    output.Write(bytes, 0, size);
            }
        }
    }

    [MTAThread]
    static int Main()
    {
        try
        {
            string root = Environment.CurrentDirectory;
            if (new Uri(root).IsUnc) return 1;
            var info = new FileInfo("source.mp4");
            if (info.Length < 16 || info.Length > 15 * 1024 * 1024 ||
                (info.Attributes & System.IO.FileAttributes.ReparsePoint) != 0) return 1;
            var folder = Finish(StorageFolder.GetFolderFromPathAsync(root));
            var input = Finish(folder.GetFileAsync("source.mp4"));
            var clip = Finish(MediaClip.CreateFromFileAsync(input));
            double duration = clip.OriginalDuration.TotalSeconds;
            if (duration <= 0 || duration > 600) return 2;
            var video = clip.GetVideoEncodingProperties();
            if (video.Width == 0 || video.Height == 0 || video.Width > 7680 || video.Height > 7680 ||
                (long)video.Width * video.Height > 34000000) return 2;
            var movie = new MediaComposition();
            movie.Clips.Add(clip);
            int count = Math.Max(1, Math.Min(10, (int)Math.Ceiling(duration / 2)));
            int width = video.Width >= video.Height ? 768 : 0;
            int height = width == 0 ? 768 : 0;
            for (int i = 0; i < count; i++)
                Sample(movie, i, (int)(duration * 1000 * (i + 0.5) / count), width, height);
            int sound = clip.EmbeddedAudioTracks.Count == 0 ? 0 : Audio(folder, input) ? 1 : -1;
            Console.WriteLine("{0} {1} {2}", (int)(duration * 1000), count, sound);
            return 0;
        }
        catch (Exception) { return 1; }
    }
}
