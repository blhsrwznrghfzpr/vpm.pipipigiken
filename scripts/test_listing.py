import copy
import hashlib
import io
import json
import unittest
import zipfile

from build_listing import check_preserved, make_listing, manifest_from_zip, releases

SOURCE = {'name': 'Test tools', 'id': 'jp.example.vpm', 'url': 'https://example.jp/vpm.json', 'author': {'name': 'Test'}}
REPO = {'repository': 'owner/tool', 'publishedSince': '2026-12-16T00:00:00Z'}


def manifest(name, version):
    return {'name': name, 'version': version, 'displayName': name, 'url': f'https://example.jp/{name}-{version}.zip', 'zipSHA256': 'a' * 64}


def package_zip(value, nested=False):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('source/package.json' if nested else 'package.json', json.dumps(value))
    return buffer.getvalue()


class MultiRepositoryTests(unittest.TestCase):
    def test_independent_tools_and_versions(self):
        one = manifest('jp.example.first', '1.2.3')
        two = manifest('jp.example.second', '0.1.0')
        old = manifest('jp.example.first', '1.0.0')
        listing = make_listing(SOURCE, [one, two, old])
        self.assertEqual(set(listing['packages']), {'jp.example.first', 'jp.example.second'})
        self.assertEqual(set(listing['packages']['jp.example.first']['versions']), {'1.2.3', '1.0.0'})
        self.assertEqual(listing['packages']['jp.example.second']['versions']['0.1.0'], two)

    def test_standard_zip_without_custom_metadata(self):
        value = manifest('jp.example.first', '1.2.3')
        value['url'] = 'https://stale.example.com/old.zip'
        data = package_zip(value)
        actual = manifest_from_zip(data, 'https://example.jp/current.zip')
        self.assertEqual(actual['url'], 'https://example.jp/current.zip')
        self.assertEqual(actual['zipSHA256'], hashlib.sha256(data).hexdigest())
        self.assertIsNone(manifest_from_zip(package_zip(value, nested=True), 'https://example.jp/source.zip'))

    def test_all_pages_including_prereleases_excluding_drafts(self):
        def release(draft=False, prerelease=False):
            return {'draft': draft, 'prerelease': prerelease, 'published_at': REPO['publishedSince'], 'assets': [
                {'name': 'tool.zip', 'browser_download_url': 'https://example.jp/tool.zip'},
                {'name': 'tool.unitypackage', 'browser_download_url': 'https://example.jp/tool.unitypackage'}]}
        pages = iter([[release(True), release(prerelease=True)], [release()], []])
        urls, downloads = [], []
        def fetch(url, api=False):
            self.assertTrue(api)
            urls.append(url)
            return next(pages)
        def download(url):
            downloads.append(url)
            version = '1.2.3-alpha.1' if len(downloads) == 1 else '1.2.3'
            return package_zip(manifest('jp.example.first', version))
        result = list(releases(REPO, fetch, download))
        self.assertEqual([item['version'] for item in result], ['1.2.3-alpha.1', '1.2.3'])
        self.assertTrue(urls[-1].endswith('page=3'))
        self.assertEqual(downloads, ['https://example.jp/tool.zip'] * 2)

    def test_published_since_includes_boundary_before_downloading(self):
        def release(timestamp, version):
            return {'draft': False, 'prerelease': '-' in version, 'published_at': timestamp,
                    'assets': [{'name': 'tool.zip', 'browser_download_url': f'https://example.jp/{version}'}]}

        pages = iter([[release('2026-12-16T00:00:01Z', '1.0.0'),
                       release('2026-12-15T23:59:59Z', '0.9.0')],
                      [release('2026-12-16T00:00:00Z', '1.0.0-rc.1')], []])
        def download(url):
            version = url.rsplit('/', 1)[1]
            self.assertNotEqual(version, '0.9.0')
            return package_zip(manifest('jp.example.tool', version))

        items = releases(REPO, lambda url, api: next(pages), download)
        listing = make_listing(SOURCE, items)
        self.assertEqual(set(listing['packages']['jp.example.tool']['versions']), {'1.0.0', '1.0.0-rc.1'})
        with self.assertRaises(ValueError):
            list(releases(dict(REPO, publishedSince='invalid'), lambda url, api: []))

    def test_repository_requires_both_fields(self):
        for entry in ('owner/tool', {'repository': 'owner/tool'}, {'publishedSince': REPO['publishedSince']}):
            with self.subTest(entry=entry), self.assertRaisesRegex(ValueError, 'githubRepos'):
                list(releases(entry, lambda url, api: []))

    def test_semver_prerelease_identifiers(self):
        for version in ('1.0.0-alpha.1', '1.0.0-beta.2+build.7', '1.0.0-rc.1'):
            make_listing(SOURCE, [manifest('jp.example.tool', version)])
        for version in ('1.0.0-', '1.0.0-alpha.01', '1.0.0-a..b', '1.0.0.1'):
            with self.assertRaises(ValueError):
                make_listing(SOURCE, [manifest('jp.example.tool', version)])

    def test_prerelease_cannot_publish_as_stable(self):
        asset = {'name': 'tool.zip', 'browser_download_url': 'https://example.jp/tool.zip'}
        for version in ('1.0.0', '1.0.0+build-1'):
            release = {'draft': False, 'prerelease': True, 'assets': [asset],
                       'published_at': REPO['publishedSince']}
            pages = iter([[release], []])
            data = package_zip(manifest('jp.example.tool', version))
            with self.assertRaisesRegex(ValueError, 'Expected prerelease'):
                list(releases(REPO, lambda url, api: next(pages), lambda url: data))

    def test_retired_ids_are_hidden_with_all_old_versions(self):
        source = dict(SOURCE, retiredPackages={'jp.example.old': 'jp.example.new'})
        old = [manifest('jp.example.old', version) for version in ('0.2.2', '0.2.5')]
        new = manifest('jp.example.new', '0.2.6')
        new['legacyPackages'] = ['jp.example.old']
        other = manifest('jp.example.other', '1.0.0')
        previous = make_listing(SOURCE, old + [new, other])
        current = make_listing(source, old + [new, other])
        self.assertEqual(set(current['packages']), {'jp.example.new', 'jp.example.other'})
        self.assertEqual(current['packages']['jp.example.new']['versions']['0.2.6'], new)
        check_preserved(previous, current, retired=source['retiredPackages'])
        check_preserved(current, current, retired=source['retiredPackages'])
        with self.assertRaisesRegex(ValueError, 'disappeared'):
            check_preserved(previous, current)
        broken = copy.deepcopy(current)
        del broken['packages']['jp.example.other']
        with self.assertRaisesRegex(ValueError, 'disappeared'):
            check_preserved(previous, broken, retired=source['retiredPackages'])

    def test_retirement_requires_available_migration_target(self):
        source = dict(SOURCE, retiredPackages={'jp.example.old': 'jp.example.new'})
        old = manifest('jp.example.old', '0.2.5')
        new = manifest('jp.example.new', '0.2.6')
        other = manifest('jp.example.other', '1.0.0')
        for items in ([old, other], [old, new, other]):
            with self.assertRaisesRegex(ValueError, 'migration target'):
                make_listing(source, items)
        new['legacyPackages'] = ['jp.example.old']
        other['vpmDependencies'] = {'jp.example.old': '0.2.5'}
        with self.assertRaisesRegex(ValueError, 'depends on a retired'):
            make_listing(source, [old, new, other])

    def test_duplicates_fail_instead_of_overwriting(self):
        item = manifest('jp.example.first', '1.2.3')
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            make_listing(SOURCE, [item, item])

    def test_existing_versions_and_identity_are_preserved(self):
        old = manifest('jp.example.first', '1.2.3')
        previous = make_listing(SOURCE, [old])
        current = make_listing(SOURCE, [old, manifest('jp.example.second', '0.1.0')])
        check_preserved(previous, current)
        for modification in ('remove', 'url', 'hash', 'identity'):
            broken = copy.deepcopy(current)
            if modification == 'remove':
                del broken['packages']['jp.example.first']
            elif modification == 'identity':
                broken['id'] = 'new-id'
            else:
                item = broken['packages']['jp.example.first']['versions']['1.2.3']
                item['url' if modification == 'url' else 'zipSHA256'] = 'changed'
            with self.assertRaises(ValueError):
                check_preserved(previous, broken)

    def test_approved_migration_requires_exact_old_and_new_hashes(self):
        old = manifest('jp.example.first', '1.2.3')
        new = copy.deepcopy(old)
        new['url'] = 'https://example.jp/new-location.zip'
        new['zipSHA256'] = 'b' * 64
        previous = make_listing(SOURCE, [old])
        current = make_listing(SOURCE, [new])
        transition = {'jp.example.first@1.2.3': {
            'from': {key: old[key] for key in ('url', 'zipSHA256')},
            'to': {key: new[key] for key in ('url', 'zipSHA256')},
        }}
        with self.assertRaises(ValueError):
            check_preserved(previous, current)
        check_preserved(previous, current, transition)
        for side in ('from', 'to'):
            incorrect = copy.deepcopy(transition)
            incorrect['jp.example.first@1.2.3'][side]['zipSHA256'] = 'c' * 64
            with self.assertRaises(ValueError):
                check_preserved(previous, current, incorrect)
        with self.assertRaises(ValueError):
            check_preserved(current, previous, transition)


if __name__ == '__main__':
    unittest.main()
