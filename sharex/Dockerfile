FROM node:alpine@sha256:86e5f875d14818ce8131f24a3e8936c20694140045b8f03b645e60534852424e

RUN apk add git

WORKDIR /sharex

RUN git clone https://github.com/TannerReynolds/ShareX-Upload-Server.git ./ && \
    npm i

COPY config.json src

EXPOSE 80

CMD node src/index.js
