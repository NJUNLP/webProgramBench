# Offline Kolibri Studio channels

Three public [Kolibri Studio](https://studio.learningequality.org) channels are shipped as **attached drives**, so that local channel import and content use can run without network access. They are test fixtures for WebCloneSuite, not part of the Kolibri application.

## Drives

Each directory is one drive, in the layout Kolibri writes when exporting to a disk:

```text
drive-N/
  KOLIBRI_DATA/
    content/
      databases/<channel-id>.sqlite3   # channel database
      storage/<x>/<y>/<md5>.<ext>      # content files, named by MD5 digest
      manifest.json                    # which nodes were exported
```

| Drive | Channel | Version | Content on the drive | License of every content node |
| --- | --- | --- | --- | --- |
| `drive-1` | Global Youth Communities `5d53b37cc90e50128a40e293d9fadb27` | 2 | The complete channel: 37 PDF documents | Public Domain |
| `drive-2` | WiiXii `b06dd546e8ba4b44bf921862c9948ffe` | 45 | Topics "Acertijo 2" and "Acertijo 3": 2 videos, 2 exercises, 2 PDF documents | CC BY-SA |
| `drive-3` | School of Thought `305b12ea5ea84fa18f933705c23f5ee0` | 2 | Three HTML5 interactives from "Logical Fallacies" | CC BY |

`drive-2` and `drive-3` carry the complete channel database but only the files of the listed topics, exactly like a partial export made by a Kolibri user. The other resources of those channels show as not available on the device.

## Provenance

- `drive-1` was downloaded from Studio: the database from `https://studio.learningequality.org/content/databases/<channel-id>.sqlite3`, and each PDF from `.../content/storage/<x>/<y>/<md5>.pdf`. Every file was checked against the size and MD5 digest recorded in the database. Its manifest was written with Kolibri's native `ContentManifest` class.
- `drive-2` and `drive-3` were produced by Kolibri 0.19.5 itself, so the layout is that of a real export:

  ```sh
  kolibri manage importchannel network <channel-id>
  kolibri manage importcontent --node_ids <topic-ids> network <channel-id>
  kolibri manage exportchannel <channel-id> <drive>/KOLIBRI_DATA
  kolibri manage exportcontent --node_ids <topic-ids> <channel-id> <drive>/KOLIBRI_DATA
  ```

  Topic IDs: `drive-2` uses `524dd94e7a8c4f9389cd93e45100a46b` and `be34985a824d4bfea1f420eddfe5b412`; `drive-3` uses `0c0791af64f55e8e824852d7279ef0c4`, `9489af29fe7e54dc8560e9b9e097cedb` and `2eff1839d7bb5f0a860c52cddec9e2b3`.

## Licensing

The license column repeats what each publisher declares on every non-topic node in the Studio channel database. It records that declaration; it is not an independent legal review. Do not assume that other Studio channels may be redistributed.

## Importing

With a drive mounted read-only, for example at `/media/wcs-drive-1`:

```sh
kolibri manage importchannel disk <channel-id> /media/wcs-drive-1/KOLIBRI_DATA
kolibri manage importcontent --fail-on-error disk <channel-id> /media/wcs-drive-1/KOLIBRI_DATA
```

In the device content wizard the drives appear under **Attached drive or memory card**. Kolibri lists a mounted directory as a drive when its `KOLIBRI_DATA/content/databases` holds a channel database; a USB or removable device is not required.
