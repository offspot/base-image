# add zimcheck to host for on-device diagnostics
wget -O ./zim-tools.tar.xz https://download.openzim.org/release/zim-tools/zim-tools_linux-aarch64-musl.tar.gz \
&& mkdir -p ./zim-tools \
&& tar -x -C ./zim-tools --strip-components=1 -f ./zim-tools.tar.xz \
&& mv ./zim-tools/zimcheck ${ROOTFS_DIR}/usr/local/bin/ \
&& rm -rf ./zim-tools \
&& rm -r ./zim-tools.tar.xz
