import re

from .common import InfoExtractor
from ..utils import (
    ExtractorError,
    clean_html,
    parse_duration,
    unified_strdate,
    urljoin,
)


class UscreenIE(InfoExtractor):
    IE_NAME = 'uscreen'
    _VALID_URL = r'https?://(?P<host>[^/]+)/programs/(?P<id>[^/?#]+)'
    _TESTS = [{
        'url': 'https://chinauncensored.tv/programs/podcast-322',
        'info_dict': {
            'id': 'podcast-322',
            'title': str,
        },
        'playlist_mincount': 1,
    }]

    def _extract_metadata(self, main_page, program_html, video_id):
        """Extract metadata from program pages."""
        metadata = {}

        # Release date - try uploadDate from JSON-LD first (most accurate)
        upload_date_match = re.search(r'uploadDate["\']?\s*:\s*["\'](\d{4}-\d{2}-\d{2})', main_page)
        if upload_date_match:
            metadata['release_date'] = upload_date_match.group(1).replace('-', '')

        # Title
        title = self._html_search_meta(
            ['og:title', 'twitter:title'], main_page, default=None)
        metadata['title'] = title

        # Episode number from title (e.g., "#322 ...")
        if title:
            ep_match = re.search(r'^#(\d+)', title)
            if ep_match:
                metadata['episode_number'] = int(ep_match.group(1))

        # Thumbnail - prefer poster from video tag, fallback to og:image
        poster_match = re.search(r'poster="([^"]+)"', program_html)
        if poster_match:
            metadata['thumbnail'] = poster_match.group(1)
        else:
            metadata['thumbnail'] = self._html_search_meta(
                ['og:image', 'twitter:image'], main_page, default=None)

        # Description from editor-content
        desc_match = re.search(
            r'<div class="editor-content">(.*?)</div>',
            program_html, re.DOTALL)
        if desc_match:
            metadata['description'] = clean_html(desc_match.group(1))

        # Duration - try ISO 8601 format from JSON-LD first (e.g., "PT1H4M6S")
        iso_duration = re.search(r'"duration"\s*:\s*"(PT[^"]+)"', main_page)
        if iso_duration:
            metadata['duration'] = parse_duration(iso_duration.group(1))
        else:
            # Fallback to HH:MM:SS format in page
            duration_match = re.search(r'>(\d+:\d+:\d+)<', program_html)
            if not duration_match:
                duration_match = re.search(r'>(\d+:\d+)<', program_html)
            if duration_match:
                metadata['duration'] = parse_duration(duration_match.group(1))

        # Try to extract stats JSON for more metadata
        stats_match = re.search(
            r'data-program-video-stats-value="([^"]*)"', program_html)
        if stats_match:
            import json
            try:
                stats_json = stats_match.group(1).replace('&quot;', '"')
                stats = json.loads(stats_json)
                metadata['uploader'] = stats.get('author_title')
                metadata['uploader_id'] = str(stats.get('author_id', ''))
                metadata['channel'] = stats.get('content_title')
            except (json.JSONDecodeError, KeyError):
                pass

        # Release date fallbacks (only if not already found from uploadDate)
        if 'release_date' not in metadata:
            # Try startDate from calendar data (less reliable - may be scheduled date)
            date_match = re.search(r'startDate(?:&quot;|"):(?:&quot;|")(\d{4}-\d{2}-\d{2})(?:&quot;|")', program_html)
            if date_match:
                metadata['release_date'] = date_match.group(1).replace('-', '')
            else:
                # Fallback: try "Released" text
                release_match = re.search(r'>Released</div>.*?>([^<]+)<', program_html, re.DOTALL)
                if release_match:
                    metadata['release_date'] = unified_strdate(release_match.group(1).strip())

        # Categories
        categories = re.findall(
            r'<a[^>]*class="category[^"]*"[^>]*>([^<]+)</a>', program_html)
        if categories:
            metadata['categories'] = categories

        # Authors/creators
        authors = re.findall(
            r'<span class="content-author-name[^>]*>([^<]+)</span>', program_html)
        if authors:
            metadata['creators'] = authors

        # Subtitles info
        subtitle_match = re.search(
            r'<track[^>]*label="([^"]*)"[^>]*src="([^"]*)"', program_html)
        if subtitle_match:
            metadata['subtitles'] = {
                'en': [{'url': subtitle_match.group(2), 'name': subtitle_match.group(1)}]
            }

        # Content ID (numeric)
        content_id_match = re.search(r'data-program-id="(\d+)"', program_html)
        if content_id_match:
            metadata['content_id'] = content_id_match.group(1)

        return metadata

    def _real_extract(self, url):
        mobj = self._match_valid_url(url)
        host = mobj.group('host')
        video_id = mobj.group('id')
        base_url = f'https://{host}'

        # Get main page for title and auth check
        main_page = self._download_webpage(url, video_id, fatal=False) or ''
        title = self._html_search_meta(
            ['og:title', 'twitter:title'], main_page, default=video_id)

        # Check if user is logged in by looking for user ID in page
        is_logged_in = 'pixel_user' in main_page and re.search(
            r'gon\.pixel_user\s*=\s*\d+', main_page)

        # Try to get the video stream from program_content first
        program_content_url = f'{base_url}/programs/{video_id}/program_content'
        program_html = self._download_webpage(
            program_content_url, video_id, note='Downloading program content',
            fatal=False) or ''

        # Extract metadata
        metadata = self._extract_metadata(main_page, program_html, video_id)

        # Look for Mux stream URL (only available when logged in)
        mux_match = re.search(
            r'src="(https://stream\.mux\.com/[^"]+\.m3u8[^"]*)"', program_html)

        # Fetch the resources page to get download links
        resources_url = f'{base_url}/programs/{video_id}/resources'
        resources_html = self._download_webpage(
            resources_url, video_id, note='Downloading resources page',
            fatal=False) or ''

        # Find all file download links with their filenames
        # Pattern: href="/programs/.../files/ID" ... filename.ext
        file_matches = re.findall(
            r'href="(/programs/[^"]+/files/(\d+))"[^>]*>.*?'
            r'<div[^>]*>[\s]*([^<]+\.(\w+))[\s]*</div>',
            resources_html, re.DOTALL)

        if not file_matches:
            # Fallback: just find file URLs without filename info
            file_urls = re.findall(
                r'href="(/programs/[^"]+/files/\d+)"', resources_html)

            if file_urls:
                file_matches = [(path, re.search(r'/files/(\d+)', path).group(1), None, None)
                               for path in file_urls]

        # Common metadata for all entries
        common_info = {
            'description': metadata.get('description'),
            'thumbnail': metadata.get('thumbnail'),
            'duration': metadata.get('duration'),
            'release_date': metadata.get('release_date'),
            'episode_number': metadata.get('episode_number'),
            'uploader': metadata.get('uploader'),
            'uploader_id': metadata.get('uploader_id'),
            'channel': metadata.get('channel'),
            'categories': metadata.get('categories'),
            'creators': metadata.get('creators'),
        }

        # If we have a Mux stream, prefer that for video
        if mux_match:
            entries = [{
                'id': video_id,
                'title': title,
                'url': mux_match.group(1),
                'ext': 'mp4',
                **common_info,
            }]
            # Add downloadable files as additional formats/entries
            for file_path, file_id, filename, ext in file_matches:
                file_url = urljoin(base_url, file_path)
                entry = {
                    'id': file_id,
                    'title': f'{title} ({ext.upper() if ext else "download"})',
                    'url': file_url,
                    **common_info,
                }
                if ext:
                    entry['ext'] = ext.lower()
                entries.append(entry)

            if len(entries) == 1:
                return entries[0]
            return self.playlist_result(entries, video_id, title)

        # No video stream - check if we have downloadable files
        if file_matches:
            if not is_logged_in:
                self.report_warning(
                    'Not logged in. File downloads may require authentication. '
                    'Use --cookies-from-browser to provide login cookies.')

            entries = []
            for file_path, file_id, filename, ext in file_matches:
                file_url = urljoin(base_url, file_path)
                entry = {
                    'id': file_id,
                    'title': title if len(file_matches) == 1 else f'{title} - {file_id}',
                    'url': file_url,
                    **common_info,
                }
                if ext:
                    entry['ext'] = ext.lower()
                entries.append(entry)

            if len(entries) == 1:
                return entries[0]
            return self.playlist_result(entries, video_id, title)

        # No content found
        if not is_logged_in:
            raise ExtractorError(
                'No video or downloadable files found. '
                'This content may require a subscription. '
                'Use --cookies-from-browser to provide login cookies.',
                expected=True)

        self.raise_no_formats('No downloadable content found')


class UscreenCategoryIE(InfoExtractor):
    IE_NAME = 'uscreen:category'
    _VALID_URL = r'https?://(?P<host>[^/]+)/categories/(?P<id>[^/?#]+)'
    _TESTS = [{
        'url': 'https://chinauncensored.tv/categories/category-0h7U2LrFGuo',
        'info_dict': {
            'id': 'category-0h7U2LrFGuo',
            'title': str,
        },
        'playlist_mincount': 100,
    }]

    def _real_extract(self, url):
        mobj = self._match_valid_url(url)
        host = mobj.group('host')
        category_id = mobj.group('id')
        base_url = f'https://{host}'

        # Get category page for title
        main_page = self._download_webpage(url, category_id, fatal=False) or ''
        title = self._html_search_meta(
            ['og:title', 'twitter:title'], main_page, default=category_id)

        entries = []
        seen_slugs = set()
        page = 1

        while True:
            search_url = (
                f'https://api.uscreencdn.com/categories/{category_id}/search'
                f'?format=turbo_stream&page={page}'
            )
            page_html = self._download_webpage(
                search_url, category_id,
                note=f'Downloading catalog page {page}',
                headers={
                    'Accept': 'text/vnd.turbo-stream.html',
                    'X-Fastly-Origin': host.split('.')[0],
                },
                fatal=False) or ''

            # Extract unique program slugs
            slugs = re.findall(r'href="/programs/([^?"]+)\?category_id', page_html)

            if not slugs:
                break

            # Deduplicate (each video appears twice - image link and title link)
            new_slugs = []
            for slug in slugs:
                if slug not in seen_slugs:
                    seen_slugs.add(slug)
                    new_slugs.append(slug)

            if not new_slugs:
                break

            # Extract metadata for each video
            for slug in new_slugs:
                # Find the swiper-slide containing this slug
                slide_match = re.search(
                    rf'<swiper-slide[^>]*data-card="video_(\d+)"[^>]*'
                    rf'data-short-description="([^"]*)"[^>]*>.*?'
                    rf'href="/programs/{re.escape(slug)}\?.*?'
                    rf'alt="([^"]*)".*?'
                    rf'src="([^"]*\?[^"]*width=350)".*?'
                    rf'<span class="badge-item">([^<]*)</span>',
                    page_html, re.DOTALL)

                entry = {
                    '_type': 'url',
                    'url': f'{base_url}/programs/{slug}',
                    'id': slug,
                    'ie_key': UscreenIE.ie_key(),
                }

                if slide_match:
                    video_id, description, alt_title, thumbnail, duration = slide_match.groups()
                    entry.update({
                        'title': alt_title,
                        'description': description,
                        'thumbnail': thumbnail,
                        'duration_string': duration,
                    })
                else:
                    entry['title'] = slug

                entries.append(entry)

            page += 1

            # Safety limit
            if page > 50:
                self.report_warning('Reached page limit (50)')
                break

        return self.playlist_result(entries, category_id, title)
