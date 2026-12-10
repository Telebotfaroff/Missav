# MissAV API Laboratory

[![Open in Google Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/Telebotfaroff/Missav/blob/main/MissAV_API_Laboratory.ipynb)

## Run the notebook

Open **MissAV API Laboratory** directly in Google Colab:

[Open in Colab](https://colab.research.google.com/github/Telebotfaroff/Missav/blob/main/MissAV_API_Laboratory.ipynb)

The notebook provides a standalone environment to install and test the unofficial MissAV Python API wrapper. It includes:

- Runtime and dependency setup
- Video search
- Video metadata extraction
- HLS quality selection and download testing
- Download output inspection

Run the cells from top to bottom. Set the video URL and search query in the notebook's configuration cells before running the relevant tests.

## GitHub Actions live test

The **MissAV search and download test** workflow runs the upstream API search and a separate direct-video metadata/HLS download test.

- It runs on relevant pushes to main.
- It can also be started manually from the repository's Actions tab.
- Default search query: ABF-114.
- Default direct video URL: https://missav.ws/en/abf-114.
- Search and direct-download results are reported separately.
- A short-lived artifact contains the JSON report and any downloaded test output.

A failed search does not prevent the independent direct-download test from running.

## Notebook

- [MissAV_API_Laboratory.ipynb](MissAV_API_Laboratory.ipynb)
- [GitHub Actions workflow](.github/workflows/missav-test.yml)
