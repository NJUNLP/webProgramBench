FROM wcs/ground:0.1.0
USER root
# A test website owns its source and its real analysis environment. This is not
# a production website image; sharing the built ground layers saves test setup.
RUN uv venv --python /usr/bin/python3.12 /opt/serena \
    && uv pip install --python /opt/serena/bin/python 'serena-agent==1.7.0' \
    && uv cache clean
# This fixture preinstalls Serena 1.7.0's Pyright version so the test does not
# depend on runtime PyPI connectivity. Real websites may use Serena's downloader.
RUN npm install --global pyright@1.1.403 \
    && npm cache clean --force \
    && pyright --version
COPY app.py /site/app.py
COPY serena_config.yml /workspace/.serena/serena_config.yml
RUN /opt/serena/bin/serena project index /site
WORKDIR /site
CMD ["python3", "/site/app.py"]
