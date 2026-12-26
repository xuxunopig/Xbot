"""No live URLs, keys, media libraries or third-party files."""
from io import BytesIO
import unittest
from unittest.mock import patch

import httpx
from PIL import Image

from xbot import media


PAGE = "https://www.example.org/posts/read"


def response(mime, data):
    return httpx.Response(200, content=data, headers={"content-type": mime})


class Media(unittest.TestCase):
    def setUp(self):
        out=BytesIO()
        Image.new("RGB",(4,5),"orange").save(out,format="PNG")
        self.png=out.getvalue()

    def mock(self,*answers):
        queue=iter(answers)
        self.requests=[]

        def send(request):
            self.requests.append(str(request.url))
            return next(queue)

        stub=patch.object(media.providers,"public_transport",side_effect=lambda: httpx.MockTransport(send))
        stub.start()
        self.addCleanup(stub.stop)

    def test_same_origin(self):
        self.mock(response("text/html",'<script>bad</script><img src="/a.png"><a href="/a.png">file</a>'),
                  response("image/png",self.png))
        name,raw=media.download("下载 "+PAGE)
        self.assertTrue(name.endswith(".png"))
        self.assertEqual(raw,self.png)
        self.assertEqual(self.requests,[PAGE,"https://www.example.org/a.png"])

    def test_github(self):
        self.mock(response("text/plain","hello"),response("text/plain","world"))
        url="https://github.com/example/public/blob/main/docs/README.md#L2"
        self.assertEqual(media.page(url),("hello",url.split("#")[0]))
        self.assertEqual(media.download(url),("README.md",b"world"))
        self.assertEqual(self.requests,["https://raw.githubusercontent.com/example/public/main/docs/README.md"]*2)

    def test_ambiguous_and_cross_site(self):
        for body in ('<img src="/a.png"><img src="/b.png">','<img src="//other.example.org/a.png">',
                     '<img src="/a.png?token=invalid">','<video src="https://127.0.0.1/a.mp4">',
                     '<script><img src="/a.png"></script>','<audio src="http://www.example.org/a.mp3">'):
            self.mock(response("text/html",body))
            with self.assertRaises(ValueError):
                media.download(PAGE)
            self.assertEqual(self.requests,[PAGE])

    def test_page(self):
        self.mock(response("text/html","<style>ignore</style><p>Hello</p><script>ignore</script>world"))
        self.assertEqual(media.page(PAGE),("Hello\nworld",PAGE))

    def test_reject_oversize_redirect_mismatches(self):
        for reply in (httpx.Response(302,headers={"location":PAGE}),
                      httpx.Response(200,headers={"content-length":"999999999"}),
                      response("image/png",b"not png"),response("image/jpeg",self.png),
                      response("video/mp4",b"0123ftyp"+"invalid".encode()*10)):
            self.mock(reply)
            with self.assertRaises(ValueError):
                media.download(PAGE)
            self.assertEqual(self.requests,[PAGE])

    def test_url_rejections(self):
        self.mock()
        for url in ("http://example.org/a","https://10.0.0.1/file","https://a:b@example.org/path",
                    PAGE+"?access_token=restricted",PAGE+"?X-Amz-Signature=restricted",
                    PAGE+"?%2574oken=restricted",PAGE+" "+PAGE,
                    "https://github.com/example/public/blob/main/%2e%2e/other.txt"):
            with self.assertRaises(ValueError):
                media.page(url)
        self.assertEqual(self.requests,[])

    def test_audio_source(self):
        clip=b"RIFF"+b"1234"+b"WAVE"+bytes(45)
        self.mock(response("text/html",'<audio><source src="song.wav"></audio>'),
                  response("audio/wav",clip))
        self.assertEqual(media.download(PAGE)[1],clip)
        self.assertEqual(self.requests[-1],"https://www.example.org/posts/song.wav")
