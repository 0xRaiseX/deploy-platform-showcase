import asyncio
from kubernetes import client, config as k8s_config
from kubernetes.client.rest import ApiException
from config import get_settings

settings = get_settings()


def _get_k8s_clients() -> tuple[client.AppsV1Api, client.CoreV1Api, client.NetworkingV1Api]:
    """Инициализирует k8s клиенты: in-cluster или по kubeconfig."""
    try:
        k8s_config.load_incluster_config()
    except k8s_config.config_exception.ConfigException:
        k8s_config.load_kube_config(config_file=settings.K3S_KUBECONFIG)
    return client.AppsV1Api(), client.CoreV1Api(), client.NetworkingV1Api()


async def create_namespace(namespace: str) -> None:
    """Создаёт namespace, если он ещё не существует."""
    loop = asyncio.get_event_loop()

    def _create():
        _, core_v1, _ = _get_k8s_clients()
        ns = client.V1Namespace(metadata=client.V1ObjectMeta(name=namespace))
        try:
            core_v1.create_namespace(ns)
        except ApiException as e:
            if e.status != 409:
                raise

    await loop.run_in_executor(None, _create)


async def deploy_to_k3s(
    namespace: str,
    name: str,
    image: str,
    env_vars: dict | None = None,
    port: int = 8080,
) -> str:
    """Создаёт или обновляет Deployment + ClusterIP Service в k3s."""
    loop = asyncio.get_event_loop()

    def _deploy():
        apps_v1, core_v1, _ = _get_k8s_clients()

        env_list = [
            client.V1EnvVar(name=k, value=v)
            for k, v in (env_vars or {}).items()
        ]

        deployment = client.V1Deployment(
            metadata=client.V1ObjectMeta(name=name, namespace=namespace),
            spec=client.V1DeploymentSpec(
                replicas=1,
                selector=client.V1LabelSelector(match_labels={"app": name}),
                template=client.V1PodTemplateSpec(
                    metadata=client.V1ObjectMeta(labels={"app": name}),
                    spec=client.V1PodSpec(
                        containers=[
                            client.V1Container(
                                name=name,
                                image=image,
                                image_pull_policy="Always",
                                ports=[client.V1ContainerPort(container_port=port)],
                                env=env_list,
                            )
                        ]
                    ),
                ),
            ),
        )

        try:
            apps_v1.create_namespaced_deployment(namespace, deployment)
        except ApiException as e:
            if e.status == 409:
                apps_v1.patch_namespaced_deployment(name, namespace, deployment)
            else:
                raise

        service = client.V1Service(
            metadata=client.V1ObjectMeta(name=name, namespace=namespace),
            spec=client.V1ServiceSpec(
                selector={"app": name},
                ports=[client.V1ServicePort(port=port, target_port=port)],
                type="ClusterIP",
            ),
        )
        try:
            core_v1.create_namespaced_service(namespace, service)
        except ApiException as e:
            if e.status != 409:
                raise

        return name

    return await loop.run_in_executor(None, _deploy)


async def create_ingress(
    namespace: str,
    name: str,
    host: str,
    service_name: str,
    service_port: int = 8080,
) -> None:
    """Создаёт или обновляет Nginx Ingress для роутинга host → service:port."""
    loop = asyncio.get_event_loop()

    def _create():
        _, _, net_v1 = _get_k8s_clients()

        ingress = client.V1Ingress(
            metadata=client.V1ObjectMeta(
                name=name,
                namespace=namespace,
                annotations={
                    "nginx.ingress.kubernetes.io/proxy-body-size": "50m",
                },
            ),
            spec=client.V1IngressSpec(
                ingress_class_name="nginx",
                rules=[
                    client.V1IngressRule(
                        host=host,
                        http=client.V1HTTPIngressRuleValue(
                            paths=[
                                client.V1HTTPIngressPath(
                                    path="/",
                                    path_type="Prefix",
                                    backend=client.V1IngressBackend(
                                        service=client.V1IngressServiceBackend(
                                            name=service_name,
                                            port=client.V1ServiceBackendPort(
                                                number=service_port,
                                            ),
                                        ),
                                    ),
                                )
                            ]
                        ),
                    )
                ],
            ),
        )

        try:
            net_v1.create_namespaced_ingress(namespace, ingress)
        except ApiException as e:
            if e.status == 409:
                net_v1.patch_namespaced_ingress(name, namespace, ingress)
            else:
                raise

    await loop.run_in_executor(None, _create)


async def get_pod_status(namespace: str, app_name: str) -> str:
    """Возвращает фазу первого пода для данного app label."""
    loop = asyncio.get_event_loop()

    def _status():
        _, core_v1, _ = _get_k8s_clients()
        pods = core_v1.list_namespaced_pod(
            namespace, label_selector=f"app={app_name}"
        )
        if not pods.items:
            return "no_pods"
        pod = pods.items[0]
        if pod.status.container_statuses:
            for cs in pod.status.container_statuses:
                if cs.state and cs.state.waiting:
                    reason = cs.state.waiting.reason or ""
                    if reason in ("CrashLoopBackOff", "Error", "OOMKilled"):
                        return reason
        return pod.status.phase or "Unknown"

    return await loop.run_in_executor(None, _status)


async def get_pod_logs(namespace: str, app_name: str, tail: int = 150) -> str:
    """Получает логи первого пода для данного app label."""
    loop = asyncio.get_event_loop()

    def _logs():
        _, core_v1, _ = _get_k8s_clients()
        pods = core_v1.list_namespaced_pod(
            namespace, label_selector=f"app={app_name}"
        )
        if not pods.items:
            return ""
        pod_name = pods.items[0].metadata.name
        try:
            return core_v1.read_namespaced_pod_log(
                pod_name, namespace, tail_lines=tail
            )
        except ApiException:
            return ""

    return await loop.run_in_executor(None, _logs)


async def delete_deployment(namespace: str, name: str) -> None:
    """Удаляет Deployment, Service и Ingress из namespace."""
    loop = asyncio.get_event_loop()

    def _delete():
        apps_v1, core_v1, net_v1 = _get_k8s_clients()
        try:
            apps_v1.delete_namespaced_deployment(name, namespace)
        except ApiException as e:
            if e.status != 404:
                raise
        try:
            core_v1.delete_namespaced_service(name, namespace)
        except ApiException as e:
            if e.status != 404:
                raise
        try:
            net_v1.delete_namespaced_ingress(name, namespace)
        except ApiException as e:
            if e.status != 404:
                raise

    await loop.run_in_executor(None, _delete)
