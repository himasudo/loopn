"""Bounded exact-revision GitHub source intake; no clone/config/hooks/builds."""
import base64
import time

from .contracts import BoundaryError
from .workspace import FrozenTree, SourceFile, MAX_BYTES, MAX_FILES, MAX_FILE_BYTES, safe_path


class GitHubSourceReader:
    def __init__(self, client, *, monotonic=time.monotonic):
        self.client, self.clock = client, monotonic

    def read(self, envelope):
        profile = self.client.profile
        if envelope.policy_digest != profile.identity or envelope.repository_id != profile.repository_id:
            raise BoundaryError('source intake requires the exact repository policy/envelope')
        deadline = self.clock() + 45
        requests = 0
        def call(function, *args):
            nonlocal requests
            requests += 1
            if requests > MAX_FILES + 8 or self.clock() >= deadline:
                raise BoundaryError('source intake exceeded request/time bounds')
            result = function(*args)
            if self.clock() >= deadline: raise BoundaryError('source intake deadline exceeded')
            return result
        def current():
            call(self.client.repository)
            if call(self.client.ref, profile.base_ref) != envelope.base_sha:
                raise BoundaryError('source base moved; fresh authorization/evidence required')
        current()
        commit = call(self.client.commit, envelope.base_sha)
        sha = commit['tree']['sha']
        document = call(self.client.read, '/git/trees/' + sha + '?recursive=1')
        if (not isinstance(document, dict) or document.get('sha') != sha or document.get('truncated') is not False
                or not isinstance(document.get('tree'), list) or len(document['tree']) > MAX_FILES * 2):
            raise BoundaryError('complete bounded Git source tree required')
        files, total, names = [], 0, set()
        for row in document['tree']:
            if not isinstance(row, dict): raise BoundaryError('invalid source tree entry')
            path = safe_path(row.get('path'))
            if path.casefold() in names: raise BoundaryError('duplicate/case-colliding source tree entry')
            names.add(path.casefold())
            if row.get('type') == 'tree' and row.get('mode') == '040000': continue
            if (row.get('type') != 'blob' or row.get('mode') not in ('100644', '100755')
                    or type(row.get('size')) is not int or not 0 <= row['size'] <= MAX_FILE_BYTES
                    or len(files) >= MAX_FILES):
                raise BoundaryError('source symlink/submodule/size/mode requires review')
            from .contracts import object_id
            blob = object_id(row.get('sha'))
            total += row['size']
            if total > MAX_BYTES: raise BoundaryError('source intake exceeds byte bound')
            value = call(self.client.read, '/git/blobs/' + blob)
            if (not isinstance(value, dict) or value.get('sha') != blob or type(value.get('size')) is not int
                    or value.get('size') != row['size']
                    or value.get('encoding') != 'base64' or not isinstance(value.get('content'), str)
                    or len(value['content']) > (MAX_FILE_BYTES + 2) // 3 * 4 + 65536):
                raise BoundaryError('bounded exact Git blob required')
            try: raw = base64.b64decode(value['content'].replace('\n', '').replace('\r', ''), validate=True)
            except (ValueError, UnicodeError): raise BoundaryError('invalid Git blob encoding') from None
            file = SourceFile(path, raw, int(row['mode'], 8))
            if len(raw) != row['size'] or file.blob_sha != blob:
                raise BoundaryError('source bytes differ from their Git identity')
            files.append(file)
        frozen = FrozenTree(tuple(files))
        if frozen.tree_sha != sha: raise BoundaryError('source intake does not reconstruct the exact base tree')
        current()
        return frozen
