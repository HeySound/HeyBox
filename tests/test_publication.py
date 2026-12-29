"""Guard versioned docs and the stable channel without contacting the store."""
import hashlib
import unittest

from scripts.check_release import ROOT, sources, published


class PublicationTest(unittest.TestCase):
    def setUp(self):
        url = "https://github.com/HeySound/HeyBox/releases/tag/v1.2.3"
        platform = "x86_64、fnOS 1.1.3100 或以上，Python 3.12。"
        self.readme = f"**正式版 1.2.3** {platform}\n[1.2.3]({url})"
        project = "HeyBox-1.2.3-x86_64-fnpack-project.tar.gz"
        contents = {project: b"project", "source.tar.gz": b"source"}
        self.sums = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in contents.items())
        contents["SHA256SUMS"] = self.sums.encode()
        self.release = {
            "tag_name": "v1.2.3", "html_url": url,
            "body": f"[飞牛官网](https://fnnas.com/) {platform}\n```text\n{self.sums}```",
            "draft": False, "prerelease": False,
            "assets": [{"name": n, "size": len(data), "state": "uploaded",
                        "digest": "sha256:" + hashlib.sha256(data).hexdigest()} for n, data in contents.items()],
        }

    def test_branch_assets_match_store_manifest(self):
        sources(ROOT)

    def test_preview_can_document_an_older_stable_release(self):
        published("1.2.3", "1.2.4 开发者预览\n" + self.readme, self.release)

    def test_beta_or_different_target_is_not_stable(self):
        for changed in (dict(draft=True), dict(prerelease=True), dict(tag_name="v1.2.4"),
                        dict(html_url="https://example.org"), dict(body=None)):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                published("1.2.3", self.readme, {**self.release, **changed})
        with self.assertRaises(ValueError):
            published("1.2.4", self.readme, self.release)
        with self.assertRaises(ValueError):
            published("1.2.3", self.readme.replace("1.2.3", "1.2.34"), self.release)

    def test_incomplete_attachment_is_detected(self):
        for changed in (dict(size=0), dict(state="new"), dict(name="wrong.tar.gz"), dict(digest=None)):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                project, *others = self.release["assets"]
                published("1.2.3", self.readme, {**self.release, "assets": [*others, {**project, **changed}]})

    def test_stale_stable_installation_paragraph(self):
        for before, after in [("正式版 1.2.3", "正式版 1.2.2"), ("x86_64", "arm64"),
                              ("1.1.3100", "1.1.31001"), ("Python 3.12", "Python 3.13")]:
            with self.subTest(field=before), self.assertRaises(ValueError):
                published("1.2.3", self.readme.replace(before, after), self.release)

    def test_release_line_endings_and_upload_order_do_not_matter(self):
        self.release["assets"].reverse()
        self.release["body"] = self.release["body"].replace("\n", "\r\n")
        published("1.2.3", self.readme, self.release)

    def test_wrong_checksum_file_or_missing_source(self):
        project, source, checksum = self.release["assets"]
        for assets in ([project, checksum], [project, source], [project, source, checksum, source],
                       [project, source, {**checksum, "digest": "sha256:" + "0" * 64}]):
            with self.subTest(assets=assets), self.assertRaises(ValueError):
                published("1.2.3", self.readme, {**self.release, "assets": assets})

    def test_release_description_cannot_repeat_or_alter_checksums(self):
        body = self.release["body"]
        for new_body in (body + "\n" + self.sums, body.replace(self.sums, ""),
                         body.replace("source.tar.gz", "source-new.tar.gz")):
            with self.subTest(body=new_body), self.assertRaises(ValueError):
                published("1.2.3", self.readme, {**self.release, "body": new_body})
