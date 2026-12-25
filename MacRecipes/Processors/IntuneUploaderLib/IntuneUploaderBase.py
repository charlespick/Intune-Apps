#!/usr/local/autopkg/python
# -*- coding: utf-8 -*-

"""
IntuneAppUploaderBase is a base class for processors that upload apps among other things to Microsoft Intune using the Microsoft Graph API.

Created by Tobias Almén

Forked from almenscorner/intune-uploader at
3b90b47f5902cc16c901962a61640d6bc767626a (IntuneUploader/IntuneUploaderLib),
Apache License 2.0 (LICENSE in this folder). Changed in this copy:

- Sign-in uses GitHub Actions workload identity federation: the job's OIDC token
  is exchanged with Entra ID for a Graph token. Client secrets and certificates
  are gone.
- Versions compare numerically, so 1.10.0 is newer than 1.9.0. With INTUNE_FORCE
  set, an existing app always counts as out of date.
- An app with no committed package, left by an interrupted upload, doesn't count
  as the current app.
- The upload checks storage's answer to every block, fetches a fresh upload URL
  when storage refuses the first block, and reports storage's status and error
  code on failure.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import time

import requests
from autopkglib import Processor, ProcessorError
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


_OIDC_AUDIENCE = "api://AzureADTokenExchange"
_TIMEOUT = 30
_UPLOAD_URI_ATTEMPTS = 4


def version_key(version) -> list:
    return [int(part) for part in re.findall(r"\d+", str(version))]


class IntuneUploaderBase(Processor):
    """IntuneUploaderBase processor"""

    def obtain_accesstoken(self, client_id: str, tenant_id: str) -> dict:
        """Obtains a Microsoft Graph token by exchanging the GitHub Actions OIDC token.

        Args:
            client_id (str): The Entra app registration that trusts the job.
            tenant_id (str): The tenant ID.

        Returns:
            dict: The token response.
        """
        request_url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
        request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
        if not request_url or not request_token:
            raise ProcessorError(
                "No GitHub Actions OIDC endpoint. Run in a GitHub Actions job "
                "with 'permissions: id-token: write'."
            )

        # A fresh OIDC token per call: it is short-lived.
        response = requests.get(
            request_url,
            params={"audience": _OIDC_AUDIENCE},
            headers={"Authorization": f"Bearer {request_token}"},
            timeout=_TIMEOUT,
        )
        if response.status_code != 200:
            raise ProcessorError(
                f"GitHub OIDC token request failed: HTTP {response.status_code}"
            )
        id_token = response.json().get("value")
        if not id_token:
            raise ProcessorError("GitHub OIDC token response had no 'value'")

        response = requests.post(
            f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token",
            data={
                "client_id": client_id,
                "scope": "https://graph.microsoft.com/.default",
                "grant_type": "client_credentials",
                "client_assertion_type": (
                    "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
                ),
                "client_assertion": id_token,
            },
            timeout=_TIMEOUT,
        )
        if response.status_code != 200:
            try:
                detail = response.json().get("error_description", "")
            except ValueError:
                detail = ""
            raise ProcessorError(
                f"Entra token exchange failed: HTTP {response.status_code} {detail}".strip()
            )
        return response.json()

    def makeapirequest(self, endpoint: str, token: dict, q_param=None) -> dict:
        """This function makes a request to the Graph API and returns the response as a dictionary.

        Args:
            endpoint (str): The endpoint to make the request to.
            token (dict): The access token to use for authenticating the request.
            q_param (dict, optional): The query parameters to use for the request. Defaults to None.

        Returns:
            dict: The response from the request as a dictionary.
        """

        headers = {
            "Content-Type": "application/json",
            "Authorization": "Bearer {0}".format(token["access_token"]),
        }
        retry_response_codes = [502, 503, 504]
        if q_param is not None:
            response = requests.get(endpoint, headers=headers, params=q_param)
            if response.status_code in retry_response_codes:
                self.output(
                    "Ran into issues with Graph request, waiting 10 seconds and trying again..."
                )
                time.sleep(10)
                response = requests.get(endpoint, headers=headers)
            elif response.status_code == 429:
                self.output(
                    f"Hit Graph throttling, trying again after {response.headers['Retry-After']} seconds"
                )
                while response.status_code == 429:
                    time.sleep(int(response.headers["Retry-After"]))
                    response = requests.get(endpoint, headers=headers)
        else:
            response = requests.get(endpoint, headers=headers)
            if response.status_code in retry_response_codes:
                self.output(
                    "Ran into issues with Graph request, waiting 10 seconds and trying again..."
                )
                time.sleep(10)
                response = requests.get(endpoint, headers=headers)
            elif response.status_code == 429:
                self.output(
                    f"Hit Graph throttling, trying again after {response.headers['Retry-After']} seconds"
                )
                while response.status_code == 429:
                    time.sleep(int(response.headers["Retry-After"]))
                    response = requests.get(endpoint, headers=headers)

        if response.status_code != 200:
            raise ProcessorError(
                "Request failed with ", response.status_code, " - ", response.text
            )
        json_data = json.loads(response.text)

        if "@odata.nextLink" in json_data.keys():
            record = self.makeapirequest(json_data["@odata.nextLink"], token)
            entries = len(record["value"])
            count = 0
            while count < entries:
                json_data["value"].append(record["value"][count])
                count += 1

        return json_data

    def makeapirequestPost(
        self,
        postEndpoint: str,
        token: dict,
        q_param=None,
        json_data=None,
        status_code=200,
    ) -> dict:
        """This function makes a request to the Graph API and returns the response as a dictionary.

        Args:
            postEndpoint (str): Endpoint to make the request to.
            token (dict): The access token to use for authenticating the request.
            q_param (dict, optional): The query parameters to use for the request. Defaults to None.
            json_data (dict, optional): The json data to use for the request. Defaults to None.
            status_code (int, optional): The status code to check for. Defaults to 200.

        Returns:
            dict: If there is a response, the response from the request as a dictionary.
        """

        headers = {
            "Content-Type": "application/json",
            "Authorization": "Bearer {0}".format(token["access_token"]),
        }

        if q_param is not None:
            response = requests.post(
                postEndpoint, headers=headers, params=q_param, data=json_data
            )
        else:
            response = requests.post(postEndpoint, headers=headers, data=json_data)
        if response.status_code == status_code:
            if response.text:
                json_data = json.loads(response.text)
                return json_data
        elif response.status_code == 429:
            self.output(
                f"Hit Graph throttling, trying again after {response.headers['Retry-After']} seconds"
            )
            while response.status_code == 429:
                time.sleep(int(response.headers["Retry-After"]))
                response = requests.post(postEndpoint, headers=headers, data=json_data)
        elif response.status_code == 412:
            self.output("Precondition failed, trying again...")
            time.sleep(10)
            response = requests.post(postEndpoint, headers=headers, data=json_data)
        else:
            raise ProcessorError(
                "Request failed with ", response.status_code, " - ", response.text
            )

    def makeapirequestPatch(
        self,
        patchEndpoint: str,
        token: dict,
        q_param=None,
        json_data=None,
        status_code=200,
    ) -> None:
        """This function makes a request to the Graph API and returns the response as a dictionary.

        Args:
            postEndpoint (str): Endpoint to make the request to.
            token (dict): The access token to use for authenticating the request.
            q_param (dict, optional): The query parameters to use for the request. Defaults to None.
            json_data (dict, optional): The json data to use for the request. Defaults to None.
            status_code (int, optional): The status code to check for. Defaults to 200.
        """

        headers = {
            "Content-Type": "application/json",
            "Authorization": "Bearer {0}".format(token["access_token"]),
        }

        if q_param is not None:
            response = requests.patch(
                patchEndpoint, headers=headers, params=q_param, data=json_data
            )
        else:
            response = requests.patch(patchEndpoint, headers=headers, data=json_data)
        if response.status_code == status_code:
            pass
        else:
            raise ProcessorError(
                "Request failed with ", response.status_code, " - ", response.text
            )

    def makeapirequestDelete(
        self,
        deleteEndpoint: str,
        token: dict,
        q_param=None,
        jdata=None,
        status_code=200,
    ) -> None:
        """This function makes a DELETE request to the Graph API and returns the response as a dictionary.

        Args:
            deleteEndpoint (str): Endpoint to make the request to.
            token (dict): The access token to use for authenticating the request.
            q_param (dict, optional): The query parameters to use for the request. Defaults to None.
            jdata (json, optional): The json data to use for the request. Defaults to None.
            status_code (int, optional): The status code to check for. Defaults to 200.

        Raises:
            ProcessorError: If the request fails.
        """

        headers = {
            "Content-Type": "application/json",
            "Authorization": "Bearer {0}".format(token["access_token"]),
        }

        if q_param is not None:
            response = requests.delete(
                deleteEndpoint, headers=headers, params=q_param, data=jdata
            )
        else:
            response = requests.delete(deleteEndpoint, headers=headers, data=jdata)
        if response.status_code == status_code:
            pass
        else:
            raise ProcessorError(
                "Request failed with ", response.status_code, " - ", response.text
            )

    def encrypt_app(self) -> tuple:
        """Encrypts the app with AES-256 in CBC mode.

        Returns:
            tuple: Tuple containing:
                str: The encrypted app.
                dict: The encryption info.
        """
        encryptionKey = os.urandom(32)
        hmacKey = os.urandom(32)
        initializationVector = os.urandom(16)
        profileIdentifier = "ProfileVersion1"
        fileDigestAlgorithm = "SHA256"

        with open(self.app_file, "rb") as f:
            plaintext = f.read()

        # Pad the plaintext to a multiple of 16 bytes
        padder = padding.PKCS7(128).padder()
        padded_plaintext = padder.update(plaintext) + padder.finalize()

        # Encrypt the padded plaintext using AES-256 in CBC mode
        cipher = Cipher(algorithms.AES(encryptionKey), modes.CBC(initializationVector))
        encryptor = cipher.encryptor()
        encrypted_data = encryptor.update(padded_plaintext) + encryptor.finalize()

        # Combine the IV and encrypted data into a single byte string
        iv_data = initializationVector + encrypted_data

        # Generate a HMAC-SHA256 signature of the IV and encrypted data
        h = hmac.new(hmacKey, iv_data, hashlib.sha256)
        signature = h.digest()

        # Combine the signature and IV + encrypted data into a single byte string
        encrypted_pkg = signature + iv_data

        # Generate a base64-encoded string of the encrypted package (unused)
        # encoded_pkg = base64.b64encode(encrypted_pkg).decode()

        # Generate a base64-encoded string of the encryption key
        encoded_key = base64.b64encode(encryptionKey).decode()

        # Generate a base64-encoded string of the HMAC key
        encoded_hmac_key = base64.b64encode(hmacKey).decode()

        # Generate a base64-encoded string of the file digest
        filebytes = open(self.app_file, "rb").read()
        filehash_sha256 = hashlib.sha256(filebytes)
        fileDigest = base64.b64encode(filehash_sha256.digest()).decode()

        # Generate the file encryption info dictionary
        fileEncryptionInfo = {}
        fileEncryptionInfo["@odata.type"] = "#microsoft.graph.fileEncryptionInfo"
        fileEncryptionInfo["encryptionKey"] = encoded_key
        fileEncryptionInfo["macKey"] = encoded_hmac_key
        fileEncryptionInfo["initializationVector"] = base64.b64encode(
            initializationVector
        ).decode()
        fileEncryptionInfo["profileIdentifier"] = profileIdentifier
        fileEncryptionInfo["fileDigestAlgorithm"] = fileDigestAlgorithm
        fileEncryptionInfo["fileDigest"] = fileDigest
        fileEncryptionInfo["mac"] = base64.b64encode(signature).decode()

        return (encrypted_pkg, fileEncryptionInfo)

    def appFile(self, encrypted_app_file: str) -> dict:
        """This function creates the appFile dictionary for the Microsoft Graph API.

        Args:
            encrypted_app_file (str): The path to the encrypted application file.

        Returns:
            dict: The appFile dictionary.
        """
        appFile = {}
        appFile["@odata.type"] = "#microsoft.graph.mobileAppContentFile"
        appFile["name"] = os.path.basename(self.app_file)
        appFile["size"] = os.path.getsize(self.app_file)
        appFile["sizeEncrypted"] = os.path.getsize(encrypted_app_file)
        appFile["manifest"] = None
        appFile["isDependency"] = False
        return appFile

    def create_blocklist(self, file_path: str, file_content_request_url: str) -> None:
        """Uploads a file to Azure Blob Storage using the block list upload mechanism.

        Intune sometimes hands out an upload URL that storage doesn't accept yet,
        so a refused first block fetches the URL again and starts over.

        Args:
            file_path (str): The path to the file to upload.
            file_content_request_url (str): The Graph URL of the content file,
                which holds the Azure Storage upload URL.
        """
        for attempt in range(1, _UPLOAD_URI_ATTEMPTS + 1):
            azure_storage_uri = self.makeapirequest(file_content_request_url, self.token)[
                "azureStorageUri"
            ]
            if not azure_storage_uri:
                self.delete_app()
                raise ProcessorError("Failed to get the Azure Storage upload URL")
            try:
                self._upload_blocks(file_path, azure_storage_uri)
                return
            except _FirstBlockRefused as refused:
                if attempt == _UPLOAD_URI_ATTEMPTS:
                    self.delete_app()
                    raise ProcessorError(str(refused))
                self.output(f"{refused}; fetching a new upload URL")
                time.sleep(5 * attempt)
            except ProcessorError:
                self.delete_app()
                raise

    def _upload_blocks(self, file_path: str, azure_storage_uri: str) -> None:
        started = time.monotonic()

        def refused(what, response):
            # Never report the URI or the response body: both can carry the SAS signature.
            code = response.headers.get("x-ms-error-code", "")
            return (
                f"Azure storage refused {what}: HTTP {response.status_code} {code} "
                f"after {time.monotonic() - started:.0f}s"
            ).replace("  ", " ")

        chunk_size = 6 * 1024 * 1024
        block_ids = []
        with requests.Session() as session, open(file_path, "rb") as f:
            while chunk := f.read(chunk_size):
                block_id = base64.b64encode(f"block-{len(block_ids):04}".encode()).decode()
                try:
                    r = session.put(
                        f"{azure_storage_uri}&comp=block&blockid={block_id}",
                        headers={"x-ms-blob-type": "BlockBlob"},
                        data=chunk,
                        timeout=300,
                    )
                except requests.RequestException as e:
                    raise ProcessorError(f"Failed to upload block {len(block_ids)}: {type(e).__name__}")
                if r.status_code != 201:
                    if not block_ids and r.status_code == 403:
                        raise _FirstBlockRefused(refused("block 0", r))
                    raise ProcessorError(refused(f"block {len(block_ids)}", r))
                block_ids.append(block_id)

            block_list_xml = "<BlockList>"
            for block_id in block_ids:
                block_list_xml += f"<Latest>{block_id}</Latest>"
            block_list_xml += "</BlockList>"

            # retry 5 times if the upload fails with exponential backoff
            uri = f"{azure_storage_uri}&comp=blocklist"
            headers = {"Content-Type": "application/xml"}
            r = session.put(uri, headers=headers, data=block_list_xml, timeout=_TIMEOUT)
            attempt = 1
            while r.status_code != 201 and attempt <= 5:
                wait_time = 2**attempt
                self.output(
                    f"{refused('the block list', r)}, retrying in {wait_time} seconds..."
                )
                time.sleep(wait_time)
                r = session.put(uri, headers=headers, data=block_list_xml, timeout=_TIMEOUT)
                attempt += 1
            if r.status_code != 201:
                raise ProcessorError(refused("the block list", r))
        self.output(
            f"Uploaded {len(block_ids)} blocks in {time.monotonic() - started:.0f}s",
            verbose_level=2,
        )

    def get_file_content_status(self) -> dict:
        """Returns the status of a file upload.

        Returns:
            dict: The file content status dictionary.
        """
        url = f"{self.BASE_ENDPOINT}/{self.request['id']}/{self.app_odata_type_str}/contentVersions/{self.content_version_request['id']}/files/{self.content_file_request['id']}"
        return self.makeapirequest(url, self.token)

    def delete_app(self) -> None:
        """
        Deletes an app from Intune.
        """
        if self.request.get("id") and self.content_update is False:
            self.makeapirequestDelete(
                f"{self.BASE_ENDPOINT}/{self.request['id']}", self.token
            )

    def wait_for_file_upload(self) -> None:
        """Waits for a file to be uploaded.

        Raises:
            ProcessorError: If the file upload fails or times out.
        """
        attempt = 1
        status = self.get_file_content_status()

        while status["uploadState"] != "commitFileSuccess":
            time.sleep(5)
            status = self.get_file_content_status()
            attempt += 1
            if status["uploadState"] == "commitFileFailed":
                self.delete_app()
                raise ProcessorError("Failed to commit file")
            if attempt > 20:
                self.delete_app()
                raise ProcessorError("Timed out waiting for file upload to complete")

    def wait_for_publishing_state(self, timeout: int = 60) -> None:
        """Waits for the app's publishingState to become 'published' before assignment.

        Intune rejects /assign with 400 if publishingState is not 'published' (e.g.
        still 'processing' after a recent upload). Polls every 10 s up to `timeout` s.
        """
        app_id = self.request["id"]
        for _ in range(max(1, timeout // 10)):
            app = self.makeapirequest(f"{self.BASE_ENDPOINT}/{app_id}", self.token)
            state = app.get("publishingState", "")
            if state == "published":
                return
            self.output(f"App publishingState is '{state}', waiting 10s...")
            time.sleep(10)
        raise ProcessorError(
            f"App '{app_id}' is not in a published state. "
            "The app may be stuck — delete it from the Intune admin center and re-run this recipe: "
            f"https://intune.microsoft.com/#view/Microsoft_Intune_Apps/SettingsMenu/~/0/appId/{app_id}"
        )

    def wait_for_azure_storage_uri(self) -> None:
        """Waits for an Azure Storage upload URL to be generated.

        raises:
            ProcessorError: If the Azure Storage upload URL request fails or times out.
        """
        attempt = 1
        status = self.get_file_content_status()

        while status["uploadState"] != "azureStorageUriRequestSuccess":
            time.sleep(5)
            status = self.get_file_content_status()
            attempt += 1
            if status["uploadState"] == "azureStorageUriRequestFailed":
                self.delete_app()
                raise ProcessorError("Failed to get the Azure Storage upload URL")
            if attempt > 20:
                self.delete_app()
                raise ProcessorError(
                    "Timed out waiting for the Azure Storage upload URL"
                )

    def get_matching_apps(self, displayname: str) -> list:
        """Gets a list of apps from Intune that match the specified display name.

        Args:
            displayname (str): The display name of the app.

        Returns:
            list: A list of apps that match the specified display name.
        """
        params = {
            "$filter": f"(isof('microsoft.graph.macOSDmgApp') or isof('microsoft.graph.macOSPkgApp') or isof('microsoft.graph.macOSLobApp')) and displayName eq '{displayname}'",
            "$expand": "categories",
        }
        request = self.makeapirequest(
            f"{self.BASE_ENDPOINT}", self.token, q_param=params
        )

        return request["value"]

    def get_app_categories(self) -> list:
        """Gets a list of app categories from Intune.

        Returns:
            list: A list of app categories.
        """
        categories = []

        request = self.makeapirequest(
            "https://graph.microsoft.com/beta/deviceAppManagement/mobileAppCategories",
            self.token,
        )

        for category in request["value"]:
            categories.append(category["displayName"])

        return categories

    def create_app_categories(self, categories: list) -> list:
        """Creates a list of app categories in Intune.

        Args:
            categories (list): The categories to create.

        Returns:
            list: A list of the created categories.
        """
        created_categories = []
        for category in categories:
            data = json.dumps({"displayName": category})
            request = self.makeapirequestPost(
                "https://graph.microsoft.com/beta/deviceAppManagement/mobileAppCategories",
                self.token,
                "",
                data,
                status_code=201,
            )
            created_categories.append(request)

        return created_categories

    def get_current_app(self, displayname: str, version: int, odata_type: str) -> tuple:
        """Gets the current app from Intune.

        Args:
            displayname (str): The display name of the app.
            version (int): The version of the app.

        Returns:
            tuple: The result of the request and the data returned by the request.
        """

        matching_apps = self.get_matching_apps(displayname)
        request = [
            app
            for app in matching_apps
            if app["displayName"] == displayname
            and app["@odata.type"] == odata_type
            and app.get("committedContentVersion")
        ]
        result = None
        data = {}

        if request:
            for item in request:
                item_version = (
                    item.get("primaryBundleVersion")
                    if item.get("primaryBundleVersion")
                    else item.get("buildNumber")
                )
                forced = bool(os.environ.get("INTUNE_FORCE"))
                if forced or version_key(item_version) < version_key(version):
                    result = "update"
                    item["primaryBundleVersion"] = item_version
                    data = item
                else:
                    result = "current"
                    item["primaryBundleVersion"] = item_version
                    data = item

        return result, data

    def update_categories(self, category_names: list, current_categories: list) -> None:
        """Gets the category IDs for the specified category name(s).

        Args:
            category_names (list): The category name(s).
            current_categories (list): The current categories for the app.
        """
        # Define the URL to retrieve the mobile app categories
        category_url = (
            "https://graph.microsoft.com/v1.0/deviceAppManagement/mobileAppCategories"
        )

        # Retrieve the list of mobile app categories
        categories = self.makeapirequest(category_url, self.token, "")

        # If there are current categories, get their display names
        if current_categories:
            current_categories = [c["displayName"] for c in current_categories]
            # Filter the category IDs to only include those with display names in the category_names list and not in the current_categories list
            category_ids = [
                c
                for c in categories["value"]
                if c["displayName"] in category_names
                and c["displayName"] not in current_categories
            ]
        # If there are no current categories, filter the category IDs to only include those with display names in the category_names list
        else:
            category_ids = [
                c for c in categories["value"] if c["displayName"] in category_names
            ]

        # If there are category IDs to add, add them to the app
        if category_ids:
            for category_id in category_ids:
                # Create the data payload to add the category to the app
                data = json.dumps({"@odata.id": f'{category_url}/{category_id["id"]}'})
                # Make the API request to add the category to the app
                self.makeapirequestPost(
                    f'{self.BASE_ENDPOINT}/{self.request["id"]}/categories/$ref',
                    self.token,
                    "",
                    data,
                    204,
                )

    def encode_icon(self, icon_path: str) -> str:
        """Encodes an icon file as a base64 string.

        Args:
            icon_path (str): The path to the icon file.

        Returns:
            str: The base64 encoded icon file.
        """
        with open(icon_path, "rb") as f:
            return base64.b64encode(f.read()).decode()

    def ensure_icon(self, odata_type: str, large_icon: dict) -> None:
        """Sends the app's icon again if Intune doesn't have it.

        Args:
            odata_type (str): The @odata.type of the app.
            large_icon (dict): The largeIcon value to set.

        Raises:
            ProcessorError: If the app still has no icon after three attempts.
        """
        app_url = f"{self.BASE_ENDPOINT}/{self.request['id']}"
        for attempt in range(4):
            app = self.makeapirequest(app_url, self.token)
            if (app.get("largeIcon") or {}).get("value"):
                return
            if attempt == 3:
                break
            if attempt:
                time.sleep(5)
            self.output("The app has no icon in Intune, sending it again")
            self.makeapirequestPatch(
                app_url,
                self.token,
                "",
                json.dumps({"@odata.type": odata_type, "largeIcon": large_icon}),
                204,
            )
        raise ProcessorError(f"Intune did not keep the icon of app {self.request['id']}")

    def assign_app(self, app, assignment_info: dict) -> None:
        """Assigns an app to groups.

        Args:
            app (class): The app class.
            assignment_info (dict): The assignment information.
        """
        current_assignment = self.makeapirequest(
            f"{self.BASE_ENDPOINT}/{self.request['id']}/assignments", self.token
        )
        current_group_ids = [
            c["target"].get("groupId")
            for c in current_assignment["value"]
            if c["target"].get("groupId")
        ]
        current_all_assignment = [
            c["target"].get("@odata.type")
            for c in current_assignment["value"]
            if c["target"]["@odata.type"] != "#microsoft.graph.groupAssignmentTarget"
        ]

        normalized = self._normalize_assignment_info(assignment_info)

        missing_assignment = [
            a for a in normalized if a["group_id"] is not None and a["group_id"] not in current_group_ids
        ]
        missing_all_assignment = [
            a for a in normalized if a["group_id"] is None and a["odata_type"] not in current_all_assignment
        ]
        data = {"mobileAppAssignments": []}

        for a in missing_assignment:
            data["mobileAppAssignments"].append(
                {
                    "@odata.type": "#microsoft.graph.mobileAppAssignment",
                    "target": {
                        "@odata.type": a["odata_type"],
                        "groupId": a["group_id"],
                    },
                    "intent": a["intent"],
                    "settings": None,
                }
            )

        for a in missing_all_assignment:
            data["mobileAppAssignments"].append(
                {
                    "@odata.type": "#microsoft.graph.mobileAppAssignment",
                    "target": {
                        "@odata.type": a["odata_type"],
                    },
                    "intent": a["intent"],
                    "settings": None,
                }
            )

        for assignment in current_assignment["value"]:
            data["mobileAppAssignments"].append(
                {
                    "@odata.type": "#microsoft.graph.mobileAppAssignment",
                    "target": assignment["target"],
                    "intent": assignment["intent"],
                    "settings": None,
                }
            )

        if missing_all_assignment or missing_assignment:
            self.output(
                f"Updating assignments for app {app.displayName} version {app.primaryBundleVersion}"
            )
            self.makeapirequestPost(
                f"{self.BASE_ENDPOINT}/{self.request['id']}/assign",
                self.token,
                "",
                json.dumps(data),
                200,
            )

    _ALL_ASSIGNMENT_MAP = {
        "AllUsers": "#microsoft.graph.allLicensedUsersAssignmentTarget",
        "AllDevices": "#microsoft.graph.allDevicesAssignmentTarget",
    }

    def _normalize_assignment_info(self, assignment_info):
        """Normalize recipe-format assignment_info into (odata_type, group_id, intent) dicts."""
        result = []
        for a in assignment_info:
            intent = a.get("intent", "").lower()
            if "all_assignment" in a:
                odata_type = self._ALL_ASSIGNMENT_MAP.get(
                    a["all_assignment"], a["all_assignment"]
                )
                result.append({"odata_type": odata_type, "group_id": None, "intent": intent})
            elif "group_id" in a:
                if a.get("exclude"):
                    odata_type = "#microsoft.graph.exclusionGroupAssignmentTarget"
                else:
                    odata_type = "#microsoft.graph.groupAssignmentTarget"
                result.append({"odata_type": odata_type, "group_id": a["group_id"], "intent": intent})
        return result

    def _normalize_current_assignments(self, assignments):
        result = []
        for a in assignments:
            target = a.get("target", {})
            result.append({
                "odata_type": target.get("@odata.type", ""),
                "group_id": target.get("groupId"),
                "intent": a.get("intent", "").lower(),
            })
        return result

    _ODATA_TYPE_LABELS = {
        "#microsoft.graph.allLicensedUsersAssignmentTarget": "AllUsers",
        "#microsoft.graph.allDevicesAssignmentTarget": "AllDevices",
        "#microsoft.graph.groupAssignmentTarget": "group",
        "#microsoft.graph.exclusionGroupAssignmentTarget": "exclude",
    }

    def _assignment_label(self, a):
        type_label = self._ODATA_TYPE_LABELS.get(a["odata_type"], a["odata_type"])
        target = f":{a['group_id']}" if a["group_id"] else ""
        return f"{a['intent']}({type_label}{target})"

    def sync_app_assignments(self, assignment_info, diff: bool = False) -> None:
        """Syncs app assignments to exactly match assignment_info via a full replace.

        When diff=True, reads current assignments first and skips the POST if already
        in sync, logging what would be added/removed. Default is False (unconditional
        POST, no extra read).
        """
        for a in assignment_info:
            if "exclude" not in a:
                a["exclude"] = False

        desired = self._normalize_assignment_info(assignment_info)
        display_name = self.request.get("displayName", "")

        if diff:
            current_raw = self.makeapirequest(
                f"{self.BASE_ENDPOINT}/{self.request['id']}/assignments",
                self.token,
            )
            current = self._normalize_current_assignments(current_raw["value"])

            def key(a):
                return (a["odata_type"], a["group_id"] or "", a["intent"])

            current_keys = {key(a): a for a in current}
            desired_keys = {key(a): a for a in desired}

            if current_keys == desired_keys:
                self.output(f"{display_name} assignments already in sync, skipping.")
                return

            added = [self._assignment_label(a) for k, a in desired_keys.items() if k not in current_keys]
            removed = [self._assignment_label(a) for k, a in current_keys.items() if k not in desired_keys]
            parts = []
            if added:
                parts.append(f"added: {', '.join(added)}")
            if removed:
                parts.append(f"removed: {', '.join(removed)}")
            self.output(f"{display_name} syncing assignments — {'; '.join(parts)}")

        assignments = []
        for a in desired:
            target = {"@odata.type": a["odata_type"]}
            if a["group_id"]:
                target["groupId"] = a["group_id"]
            assignments.append({
                "@odata.type": "#microsoft.graph.mobileAppAssignment",
                "target": target,
                "intent": a["intent"],
                "settings": None,
            })

        self.makeapirequestPost(
            f"{self.BASE_ENDPOINT}/{self.request['id']}/assign",
            self.token,
            "",
            json.dumps({"mobileAppAssignments": assignments}),
            200,
        )
        if not diff:
            self.output(f"{display_name} synced assignments")


class _FirstBlockRefused(Exception):
    pass


if __name__ == "__main__":
    PROCESSOR = IntuneUploaderBase()
    PROCESSOR.execute_shell()
